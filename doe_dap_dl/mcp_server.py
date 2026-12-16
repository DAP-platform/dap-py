"""MCP server exposing DAP search, guarded download and NetCDF inspection tools.

Run with `doe-dap-mcp` (stdio). Create a certificate first with `doe-dap-mcp login`;
credentials are never accepted through the MCP protocol.
"""

import argparse
import logging
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import requests
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from doe_dap_dl.dap import DAP

HOST = os.getenv("DAP_HOST", "wdh.energy.gov")
MAX_FILES = int(os.getenv("DAP_MCP_MAX_FILES", "100"))
MAX_BYTES = int(os.getenv("DAP_MCP_MAX_BYTES", str(2 * 1024**3)))   # 2 GB default
MAX_SEARCH = int(os.getenv("DAP_MCP_MAX_SEARCH", "5000"))
MAX_NC_ELEMENTS = 20_000_000
RENEW_SECONDS = 30 * 60  # certificates must be renewed hourly      # 30 minutes default
FILE_FIELDS = ("Filename", "Dataset", "date_time", "size", "file_type", "iteration", "ext1", "ext2", "ext3")
DATASET_RE = re.compile(r"^[\w.\-]+/[\w.\-]+$")
LOGIN_HINT = (
    f"Not authenticated to {HOST}. The certificate is missing or expired (they last 24 hours). "
    "Ask the user to run `doe-dap-mcp login` (add `--two-factor` for MFA datasets) in a terminal."
)

mcp = FastMCP(
    "doe-dap",
    instructions=(
        "Search and download files from the DOE Wind Data Hub (DAP). "
        "There is no dataset listing: the user must supply a Dataset ID such as 'wfip2/lidar.z04.a0' "
        "(browse https://wdh.energy.gov/data). Workflow: describe_dataset -> estimate_download -> "
        "search_files -> download_files -> inspect_netcdf / summarize_netcdf_variable.\n"
        "Filters are JSON objects. 'Dataset' is required and exact. Other keys are file attributes "
        "(file_type, date_time as YYYYMMDDHHMMSS, data_date as YYYYMMDD, ext1, level, ...). "
        "A value may be a string, a list of strings (any-of), or an object of operators: "
        "begins_with, gt, gte, lt, lte, between ([lo, hi], inclusive). Keys and values are case sensitive. "
        "Example: {\"Dataset\": \"wfip2/lidar.z04.a0\", \"file_type\": \"nc\", "
        "\"date_time\": {\"between\": [\"20151014000000\", \"20151014010000\"]}}"
    ),
)

_dap = None
_dap_created = 0.0


def _client():
    global _dap, _dap_created
    if _dap is None or not _dap.authenticated or time.time() - _dap_created > RENEW_SECONDS:
        _dap = DAP(HOST, quiet=True, confirm_downloads=False)
        _dap_created = time.time()
    if not _dap.authenticated:
        raise ValueError(LOGIN_HINT)
    return _dap


def _download_root():
    return Path(_client().download_dir).resolve()


def _human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def _check_filter(filter):
    dataset = filter.get("Dataset") if isinstance(filter, dict) else None
    if not isinstance(dataset, str) or not DATASET_RE.match(dataset):
        raise ValueError("filter must be an object with 'Dataset' like 'project/class.instance.level'.")
    return filter


def _search(filter, table):
    try:
        return _client().search(filter, table=table)
    except requests.HTTPError as e:
        raise ValueError(
            f"DAP rejected the query (HTTP {e.response.status_code}). Check the Dataset ID and filter "
            "syntax; unknown or restricted datasets also return HTTP 500."
        ) from e


def _stats(filter):
    s = _search(filter, "stats")["stats"]
    return {"file_count": s["count"], "total_bytes": s["size"], "total_size": _human(s["size"]), "date_ranges": s["days"]}


def _measure(filter):
    """Return (summary, files). The stats table is day-granular, so it only bounds sub-day windows;
    when that bound is small enough to list, count the inventory exactly instead."""
    summary = _stats(filter)
    summary["exact"] = summary["file_count"] == 0
    files = [] if summary["file_count"] == 0 else None
    if 0 < summary["file_count"] <= MAX_SEARCH:
        files = _search(filter, "inventory")
        summary.update(file_count=len(files), total_bytes=sum(f.get("size", 0) for f in files), exact=True)
        summary["total_size"] = _human(summary["total_bytes"])
    return summary, files


def _trim(record):
    return {k: record[k] for k in FILE_FIELDS if k in record}


@contextmanager
def _capture_log():
    class Handler(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    messages = []
    handler, logger = Handler(), logging.getLogger("doe_dap_dl")
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)


def _local_nc(path):
    root = _download_root()
    p = Path(path)
    p = (p if p.is_absolute() else root / p).resolve()
    if root != p and root not in p.parents:
        raise ValueError(f"Path must be inside the download directory: {root}")
    if not p.is_file():
        raise ValueError(f"No such file: {p}")
    return p


READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
LOCAL_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


@mcp.tool(annotations=READ_ONLY)
def describe_dataset(dataset: str) -> dict[str, Any]:
    """Coverage, size and file attributes of a dataset. Use first to learn what filters are valid.

    Args:
        dataset: Dataset ID, e.g. 'wfip2/lidar.z04.a0'.
    """
    filter = _check_filter({"Dataset": dataset})
    result = {"dataset": dataset, **_stats(filter)}
    if result["date_ranges"]:
        day = result["date_ranges"][0].split("-")[0]
        sample = _search({**filter, "date_time": {"between": [day + "000000", day + "235959"]}}, "inventory")
        result["sample_files"] = [_trim(r) for r in sample[:3]]
        result["available_attributes"] = sorted(sample[0]) if sample else []
    return result


@mcp.tool(annotations=READ_ONLY)
def estimate_download(filter: dict[str, Any]) -> dict[str, Any]:
    """File count, total size and date coverage for a filter, without downloading anything.

    `exact` is false when the match is too large to list; the numbers are then day-granular upper bounds.
    """
    stats, _ = _measure(_check_filter(filter))
    stats["within_download_limits"] = stats["file_count"] <= MAX_FILES and stats["total_bytes"] <= MAX_BYTES
    stats["limits"] = {"max_files": MAX_FILES, "max_size": _human(MAX_BYTES)}
    return stats


@mcp.tool(annotations=READ_ONLY)
def search_files(filter: dict[str, Any], limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """List files matching a filter (paged). Refuses very large matches; narrow the filter or use estimate_download."""
    _check_filter(filter)
    stats, files = _measure(filter)
    if files is None:
        raise ValueError(
            f"Up to {stats['file_count']} files match (limit {MAX_SEARCH}). Narrow the filter, e.g. with a "
            f"date_time range or file_type. Matched {stats['total_size']} over {stats['date_ranges']}."
        )
    limit = max(1, min(limit, 200)) # Page cap protects the model's context; callers page with offset.
    page = files[offset : offset + limit]
    return {
        "total_matched": len(files),
        "total_size": stats["total_size"],
        "offset": offset,
        "returned": len(page),
        "files": [_trim(r) for r in page],
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True))
def download_files(filter: dict[str, Any]) -> dict[str, Any]:
    """Download all files matching a filter into the server's download directory.

    Refuses when the match exceeds the server's file-count or size limits (DAP_MCP_MAX_FILES,
    DAP_MCP_MAX_BYTES); narrow the filter instead. Existing files are skipped. Only files hosted
    on S3 are downloaded.
    """
    _check_filter(filter)
    stats, files = _measure(filter)
    if stats["file_count"] == 0:
        raise ValueError("No files match this filter.")
    if stats["file_count"] > MAX_FILES or stats["total_bytes"] > MAX_BYTES:
        raise ValueError(
            f"{'' if stats['exact'] else 'Up to '}{stats['file_count']} files / {stats['total_size']} exceeds the limits "
            f"({MAX_FILES} files / {_human(MAX_BYTES)}). Narrow the filter, or ask the user to raise the limits."
        )
    destination = _download_root() / filter["Dataset"].replace("/", "__")
    with _capture_log() as messages:
        paths = _client().download_search(filter, path=str(destination), replace=False)
    if paths is None:
        raise ValueError("Download failed: " + "; ".join(messages[-3:]))
    root = _download_root()
    names = {Path(f["Filename"]).name for f in files or []}
    return {
        "expected_files": stats["file_count"],
        "files": sorted(str(p.relative_to(root)) for p in destination.glob("*") if p.name in names or not names),
        "summary": messages[-1] if messages else "",
        "download_dir": str(root),
    }


@mcp.tool(annotations=LOCAL_READ_ONLY)
def list_downloads(limit: int = 200) -> dict[str, Any]:
    """List files already in the download directory (paths are relative to it)."""
    root = _download_root()
    files = sorted(p for p in root.rglob("*") if p.is_file())
    return {
        "download_dir": str(root),
        "total": len(files),
        "files": [{"path": str(p.relative_to(root)), "size": _human(p.stat().st_size)} for p in files[:limit]],
    }


@mcp.tool(annotations=LOCAL_READ_ONLY)
def inspect_netcdf(path: str) -> dict[str, Any]:
    """Dimensions, variables (shape, dtype, units) and global attributes of a downloaded NetCDF file.

    Args:
        path: Path relative to the download directory (as returned by download_files).
    """
    import netCDF4

    with netCDF4.Dataset(_local_nc(path)) as ds:
        return {
            "dimensions": {n: len(d) for n, d in ds.dimensions.items()},
            "variables": {
                n: {
                    "dims": list(v.dimensions),
                    "shape": list(v.shape),
                    "dtype": str(v.dtype),
                    "units": getattr(v, "units", None),
                    "long_name": getattr(v, "long_name", None),
                }
                for n, v in list(ds.variables.items())[:200]
            },
            "global_attributes": {k: str(getattr(ds, k))[:200] for k in list(ds.ncattrs())[:30]},
        }


@mcp.tool(annotations=LOCAL_READ_ONLY)
def summarize_netcdf_variable(path: str, variable: str) -> dict[str, Any]:
    """Count, missing count, min, max, mean and std of one numeric NetCDF variable (masked/NaN values ignored)."""
    import netCDF4
    import numpy as np

    with netCDF4.Dataset(_local_nc(path)) as ds:
        if variable not in ds.variables:
            raise ValueError(f"No variable '{variable}'. Available: {list(ds.variables)[:50]}")
        var = ds.variables[variable]
        if var.dtype.kind not in "iuf":
            raise ValueError(f"'{variable}' is not numeric (dtype {var.dtype}).")
        if var.size > MAX_NC_ELEMENTS:
            raise ValueError(f"'{variable}' has {var.size} elements (limit {MAX_NC_ELEMENTS}).")
        data = np.ma.masked_invalid(var[:])
        valid = data.count()
        return {
            "variable": variable,
            "shape": list(var.shape),
            "units": getattr(var, "units", None),
            "valid": int(valid),
            "missing": int(data.size - valid),
            "min": float(data.min()) if valid else None,
            "max": float(data.max()) if valid else None,
            "mean": float(data.mean()) if valid else None,
            "std": float(data.std()) if valid else None,
        }


def _login(host, two_factor):
    dap = DAP(host)
    ok = dap.setup_two_factor_auth() if two_factor else dap.setup_cert_auth()
    sys.exit(0 if ok else 1)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="doe-dap-mcp", description="DAP MCP server (stdio).")
    sub = parser.add_subparsers(dest="command")
    login = sub.add_parser("login", help="Interactively create or renew the DAP certificate.")
    login.add_argument("--two-factor", action="store_true", help="Include an MFA code (needed for restricted datasets).")
    login.add_argument("--host", default=HOST)
    args = parser.parse_args(argv)
    if args.command == "login":
        _login(args.host, args.two_factor)
    mcp.run()


if __name__ == "__main__":
    main()
