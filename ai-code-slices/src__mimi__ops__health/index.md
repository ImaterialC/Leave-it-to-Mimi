# `src/mimi/ops/health.py` — 2289L | 93.2 KB | `python_ast` (valid) | Base: `8fa0537` | sha256-lf:85eec261e47a
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `errno`, `io`, `json`, `os`, `secrets`, `sqlite3`, `stat`, `threading`, `time`, `concurrent`, `datetime`, `hashlib`, `http`, `pathlib`, `typing`, `urllib`, `zipfile`, `mimi`, `.`, `.protocol`; 6 deferred
- **Classes (3):**
  - `_LoopbackHTTPServer(ThreadingHTTPServer)` L2040-2057 [5]
  - `_HealthRequestHandler(BaseHTTPRequestHandler)` L2060-2201 [5]
  - `DashboardHealthServer` L2204-2289 [5]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-425.py.txt`](01_L1-425.py.txt) | 1-425 | 14.4 | module: `clear_health_caches`..`_chunks` (17) |
| 2 | [`02_L426-886.py.txt`](02_L426-886.py.txt) | 426-886 | 22.7 | module: `_inspect_db_readonly`..`_validate_checkpoint_light` (3) |
| 3 | [`03_L887-1465.py.txt`](03_L887-1465.py.txt) | 887-1465 | 23.5 | module: `_inspect_agent_unit`..`_classify_health` (5) |
| 4 | [`04_L1466-2028.py.txt`](04_L1466-2028.py.txt) | 1466-2028 | 24.2 | module: `inspect_dispatch_health_with_context` |
| 5 | [`05_L2029-2289.py.txt`](05_L2029-2289.py.txt) | 2029-2289 | 8.4 | module: `inspect_dispatch_health`..`__exit__` (24) |

## Symbols

### `module`
- `clear_health_caches` 88-92 [1]
- `_utc_now_iso` 95-96 [1]
- `_loads_strict` 99-100 [1]
- `_is_reparse_or_symlink` 103-106 [1]
- `_sha256_file_readonly` 109-133 [1]
- `_file_header_sig` 136-151 [1]
- `_load_run_cached` 154-196 [1]
- `_inspect_db_readonly_cached` 199-232 [1]
- `_load_skill_status_index_cached` 235-267 [1]
- `_read_bytes_readonly` 270-282 [1]
- `_is_lock_contention` 285-290 [1]
- `_probe_lock_readonly` 293-335 [1]
- `_scan_job_hygiene_all` 338-374 [1]
- `_latest_activity_mtime` 377-405 [1]
- `_format_age` 408-415 [1]
- `_escape_like_prefix` 418-419 [1]
- `_chunks` 422-423 [1]
- `_inspect_db_readonly` 426-806 [2]
- `_inspect_collected_file` 809-836 [2]
- `_validate_checkpoint_light` 839-884 [2]
- `_inspect_agent_unit` 887-1287 [3]
  - `_verify_one` 1058-1065 [3]
- `_peek_return_envelope` 1290-1303 [3]
- `_inspect_inbox_readonly` 1306-1406 [3]
  - `_ensure_worker_loaded` 1330-1334 [3]
- `_build_idle_report` 1409-1443 [3]
- `_classify_health` 1446-1463 [3]
- `inspect_dispatch_health_with_context` 1466-2026 [4]
- `inspect_dispatch_health` 2029-2037 [5]

### `class _LoopbackHTTPServer` (2040-2057) [5]
- `__init__` 2044-2057 [5]

### `class _HealthRequestHandler` (2060-2201) [5]
- `log_message` 2064-2065 [5]
- `_send_bytes` 2067-2089 [5]
- `_send_json` 2091-2103 [5]
- `_validate_host_and_peer` 2105-2114 [5]
- `_reject_method` 2116-2126 [5]
- `do_POST` 2128-2129 [5]
- `do_PUT` 2131-2132 [5]
- `do_DELETE` 2134-2135 [5]
- `do_PATCH` 2137-2138 [5]
- `do_OPTIONS` 2140-2141 [5]
- `do_HEAD` 2143-2144 [5]
- `do_GET` 2146-2201 [5]

### `class DashboardHealthServer` (2204-2289) [5]
- `__init__` 2207-2216 [5]
- prop `host` 2218-2220 [5]
- prop `port` 2222-2226 [5]
- prop `url` 2228-2230 [5]
- prop `token` 2232-2234 [5]
- prop `is_running` 2236-2239 [5]
- `start` 2241-2261 [5]
- `stop` 2263-2282 [5]
- `__enter__` 2284-2286 [5]
- `__exit__` 2288-2289 [5]
