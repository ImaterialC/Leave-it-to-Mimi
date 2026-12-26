# `src/mimi/ops/health.py` — 2289L | 92.8 KB | `python_ast` (valid) | Base: `0305701` | sha256-lf:973116b9c206
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `errno`, `io`, `json`, `os`, `secrets`, `sqlite3`, `stat`, `threading`, `time`, `concurrent`, `datetime`, `hashlib`, `http`, `pathlib`, `typing`, `urllib`, `zipfile`, `mimi`, `.`, `.protocol`; 6 deferred
- **Classes (3):**
  - `_LoopbackHTTPServer(ThreadingHTTPServer)` L2053-2069 [5]
  - `_HealthRequestHandler(BaseHTTPRequestHandler)` L2072-2201 [5]
  - `DashboardHealthServer` L2204-2289 [5]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-444.py.txt`](01_L1-444.py.txt) | 1-444 | 15.0 | module: `clear_health_caches`..`_chunks` (19) |
| 2 | [`02_L445-905.py.txt`](02_L445-905.py.txt) | 445-905 | 22.7 | module: `_inspect_db_readonly`..`_validate_checkpoint_light` (3) |
| 3 | [`03_L906-1464.py.txt`](03_L906-1464.py.txt) | 906-1464 | 23.0 | module: `_inspect_agent_unit`..`_build_idle_report` (4) |
| 4 | [`04_L1465-2041.py.txt`](04_L1465-2041.py.txt) | 1465-2041 | 24.3 | module: `_classify_health`..`inspect_dispatch_health_with_context` (2) |
| 5 | [`05_L2042-2289.py.txt`](05_L2042-2289.py.txt) | 2042-2289 | 7.7 | module: `inspect_dispatch_health`..`__exit__` (24) |

## Symbols

### `module`
- `clear_health_caches` 87-91 [1]
- `_utc_now_iso` 94-95 [1]
- `_unique_json_pairs` 98-104 [1]
- `_reject_nonfinite` 107-108 [1]
- `_loads_strict` 111-119 [1]
- `_is_reparse_or_symlink` 122-125 [1]
- `_sha256_file_readonly` 128-152 [1]
- `_file_header_sig` 155-170 [1]
- `_load_run_cached` 173-215 [1]
- `_inspect_db_readonly_cached` 218-251 [1]
- `_load_skill_status_index_cached` 254-286 [1]
- `_read_bytes_readonly` 289-301 [1]
- `_is_lock_contention` 304-309 [1]
- `_probe_lock_readonly` 312-354 [1]
- `_scan_job_hygiene_all` 357-393 [1]
- `_latest_activity_mtime` 396-424 [1]
- `_format_age` 427-434 [1]
- `_escape_like_prefix` 437-438 [1]
- `_chunks` 441-442 [1]
- `_inspect_db_readonly` 445-825 [2]
- `_inspect_collected_file` 828-855 [2]
- `_validate_checkpoint_light` 858-903 [2]
- `_inspect_agent_unit` 906-1306 [3]
  - `_verify_one` 1077-1084 [3]
- `_peek_return_envelope` 1309-1322 [3]
- `_inspect_inbox_readonly` 1325-1425 [3]
  - `_ensure_worker_loaded` 1349-1353 [3]
- `_build_idle_report` 1428-1462 [3]
- `_classify_health` 1465-1482 [4]
- `inspect_dispatch_health_with_context` 1485-2039 [4]
- `inspect_dispatch_health` 2042-2050 [5]

### `class _LoopbackHTTPServer` (2053-2069) [5]
- `__init__` 2057-2069 [5]

### `class _HealthRequestHandler` (2072-2201) [5]
- `log_message` 2076-2077 [5]
- `_send_bytes` 2079-2101 [5]
- `_send_json` 2103-2115 [5]
- `_validate_host_and_peer` 2117-2126 [5]
- `_reject_method` 2128-2138 [5]
- `do_POST` 2140-2141 [5]
- `do_PUT` 2143-2144 [5]
- `do_DELETE` 2146-2147 [5]
- `do_PATCH` 2149-2150 [5]
- `do_OPTIONS` 2152-2153 [5]
- `do_HEAD` 2155-2156 [5]
- `do_GET` 2158-2201 [5]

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
