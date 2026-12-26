# `src/mimi/ops/health.py` — 2265L | 91.2 KB | `python_ast` (valid) | Base: `9819c5d` | sha256-lf:8c7259d7f225
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `errno`, `io`, `json`, `os`, `secrets`, `sqlite3`, `stat`, `threading`, `time`, `concurrent`, `datetime`, `hashlib`, `http`, `pathlib`, `typing`, `urllib`, `zipfile`, `mimi`, `.`, `.protocol`; 3 deferred
- **Classes (3):**
  - `_LoopbackHTTPServer(ThreadingHTTPServer)` L2029-2045 [5]
  - `_HealthRequestHandler(BaseHTTPRequestHandler)` L2048-2177 [5]
  - `DashboardHealthServer` L2180-2265 [5]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-445.py.txt`](01_L1-445.py.txt) | 1-445 | 15.0 | module: `clear_health_caches`..`_chunks` (19) |
| 2 | [`02_L446-897.py.txt`](02_L446-897.py.txt) | 446-897 | 22.1 | module: `_inspect_db_readonly`..`_validate_checkpoint_light` (3) |
| 3 | [`03_L898-1457.py.txt`](03_L898-1457.py.txt) | 898-1457 | 23.0 | module: `_inspect_agent_unit`..`_build_idle_report` (4) |
| 4 | [`04_L1458-2017.py.txt`](04_L1458-2017.py.txt) | 1458-2017 | 23.3 | module: `_classify_health`..`inspect_dispatch_health_with_context` (2) |
| 5 | [`05_L2018-2265.py.txt`](05_L2018-2265.py.txt) | 2018-2265 | 7.7 | module: `inspect_dispatch_health`..`__exit__` (24) |

## Symbols

### `module`
- `clear_health_caches` 88-92 [1]
- `_utc_now_iso` 95-96 [1]
- `_unique_json_pairs` 99-105 [1]
- `_reject_nonfinite` 108-109 [1]
- `_loads_strict` 112-120 [1]
- `_is_reparse_or_symlink` 123-126 [1]
- `_sha256_file_readonly` 129-153 [1]
- `_file_header_sig` 156-171 [1]
- `_load_run_cached` 174-216 [1]
- `_inspect_db_readonly_cached` 219-252 [1]
- `_load_skill_status_index_cached` 255-287 [1]
- `_read_bytes_readonly` 290-302 [1]
- `_is_lock_contention` 305-310 [1]
- `_probe_lock_readonly` 313-355 [1]
- `_scan_job_hygiene_all` 358-394 [1]
- `_latest_activity_mtime` 397-425 [1]
- `_format_age` 428-435 [1]
- `_escape_like_prefix` 438-439 [1]
- `_chunks` 442-443 [1]
- `_inspect_db_readonly` 446-822 [2]
- `_inspect_collected_file` 825-852 [2]
- `_validate_checkpoint_light` 855-895 [2]
- `_inspect_agent_unit` 898-1299 [3]
  - `_verify_one` 1065-1072 [3]
- `_peek_return_envelope` 1302-1315 [3]
- `_inspect_inbox_readonly` 1318-1418 [3]
  - `_ensure_worker_loaded` 1342-1346 [3]
- `_build_idle_report` 1421-1455 [3]
- `_classify_health` 1458-1475 [4]
- `inspect_dispatch_health_with_context` 1478-2015 [4]
- `inspect_dispatch_health` 2018-2026 [5]

### `class _LoopbackHTTPServer` (2029-2045) [5]
- `__init__` 2033-2045 [5]

### `class _HealthRequestHandler` (2048-2177) [5]
- `log_message` 2052-2053 [5]
- `_send_bytes` 2055-2077 [5]
- `_send_json` 2079-2091 [5]
- `_validate_host_and_peer` 2093-2102 [5]
- `_reject_method` 2104-2114 [5]
- `do_POST` 2116-2117 [5]
- `do_PUT` 2119-2120 [5]
- `do_DELETE` 2122-2123 [5]
- `do_PATCH` 2125-2126 [5]
- `do_OPTIONS` 2128-2129 [5]
- `do_HEAD` 2131-2132 [5]
- `do_GET` 2134-2177 [5]

### `class DashboardHealthServer` (2180-2265) [5]
- `__init__` 2183-2192 [5]
- prop `host` 2194-2196 [5]
- prop `port` 2198-2202 [5]
- prop `url` 2204-2206 [5]
- prop `token` 2208-2210 [5]
- prop `is_running` 2212-2215 [5]
- `start` 2217-2237 [5]
- `stop` 2239-2258 [5]
- `__enter__` 2260-2262 [5]
- `__exit__` 2264-2265 [5]
