# doe-dap-dl

This repository contains useful packages for Jupyter Notebook users to interact with data from WDH, Livewire, and the SPP data platform. Users will be able to import these packages and call high-level functions that handle all of the api calls, graphing, and interpolations to stream-line the end user's ability to analyze data.

## Example 1

```python
from doe_dap_dl import DAP
wdh = DAP('wdh.energy.gov')

wdh.setup_basic_auth(username='username', password='password')

# Search for files
filter = {
    'Dataset': 'wfip2/lidar.z04.a0',
    'date_time': {
        'between': ['20151004000000', '20151004020000']
    },
    'file_type': 'nc'
}

file_names = wdh.search(filter)

# Download files
files = wdh.download_files(file_names)
```

## Example 2

```python
from doe_dap_dl import DAP
wdh = DAP('wdh.energy.gov')

wdh.setup_basic_auth()

# Download files using order IDs
wdh.download_orders(order_ids=["order_id"])
```

## MCP server for LLM agents

An optional [Model Context Protocol](https://modelcontextprotocol.io) server lets agents search,
size-check and download DAP data, and inspect downloaded NetCDF files. It requires Python 3.10+.

```bash
pip install "doe-dap-dl[mcp]"

# Create a certificate once (the server never accepts credentials from the agent).
# Add --two-factor for datasets that require MFA. Certificates last 24 hours.
doe-dap-mcp login # --two-factor
```

Register the server in your MCP client, for example in VS Code `mcp.json`:

```json
{ "servers": { "doe-dap": { "command": "doe-dap-mcp" } } }
```

| Tool | Purpose |
| --- | --- |
| `describe_dataset` | Coverage, size and sample records for a Dataset ID |
| `estimate_download` | File count and size for a filter, without downloading |
| `search_files` | Paged list of matching files |
| `download_files` | Download matching files into the download directory, within limits |
| `list_downloads` | List files already downloaded |
| `inspect_netcdf`, `summarize_netcdf_variable` | Variables, units and basic statistics of a downloaded NetCDF file |

The DAP API has no dataset listing, so the agent needs a Dataset ID such as `wfip2/lidar.z04.a0`; 
browse them at [wdh.energy.gov/data](https://wdh.energy.gov/data).

Environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `DAP_HOST` | `wdh.energy.gov` | DAP host to connect to |
| `DAP_CERT_DIR` | `~/doe_dap_dl/certs` | Certificate location |
| `DAP_DOWNLOAD_DIR` | `~/doe_dap_dl/downloads` | Download location; NetCDF tools only read inside it |
| `DAP_MCP_MAX_FILES` | `100` | Maximum files per `download_files` call |
| `DAP_MCP_MAX_BYTES` | `2147483648` | Maximum bytes per `download_files` call |
| `DAP_MCP_MAX_SEARCH` | `5000` | Maximum matches `search_files` will list |

[Main docs](https://github.com/DAP-platform/dap-py/blob/master/docs/doe_dap_dl.md)
[Search query docs](https://github.com/DAP-platform/dap-py/blob/master/docs/download-README.md)
[Plotting docs](https://github.com/DAP-platform/dap-py/blob/master/docs/plotting.md)
