# `src/mimi/ops/health.py` — 2228L | 90.0 KB | `python_ast` (valid) | Base: `b734a22` | sha256-lf:0830a7e7860b
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `errno`, `io`, `json`, `os`, `secrets`, `sqlite3`, `stat`, `threading`, `time`, `concurrent`, `datetime`, `hashlib`, `http`, `pathlib`, `typing`, `urllib`, `zipfile`, `mimi`, `.`, `.protocol`; 3 deferred
- **Classes (3):**
  - `_LoopbackHTTPServer(ThreadingHTTPServer)` L1992-2008 [5]
  - `_HealthRequestHandler(BaseHTTPRequestHandler)` L2011-2140 [5]
  - `DashboardHealthServer` L2143-2228 [5]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-423.py.txt`](01_L1-423.py.txt) | 1-423 | 14.3 | module: `_utc_now_iso`..`_chunks` (18) |
| 2 | [`02_L424-872.py.txt`](02_L424-872.py.txt) | 424-872 | 22.0 | module: `_inspect_db_readonly`..`_validate_checkpoint_light` (3) |
| 3 | [`03_L873-1430.py.txt`](03_L873-1430.py.txt) | 873-1430 | 22.9 | module: `_inspect_agent_unit`..`_build_idle_report` (4) |
| 4 | [`04_L1431-1980.py.txt`](04_L1431-1980.py.txt) | 1431-1980 | 23.1 | module: `_classify_health`..`inspect_dispatch_health_with_context` (2) |
| 5 | [`05_L1981-2228.py.txt`](05_L1981-2228.py.txt) | 1981-2228 | 7.7 | module: `inspect_dispatch_health`..`__exit__` (24) |

## Symbols

### `module`
- `_utc_now_iso` 81-82 [1]
- `_unique_json_pairs` 85-91 [1]
- `_reject_nonfinite` 94-95 [1]
- `_loads_strict` 98-103 [1]
- `_is_reparse_or_symlink` 106-109 [1]
- `_sha256_file_readonly` 112-136 [1]
- `_file_header_sig` 139-154 [1]
- `_load_run_cached` 157-199 [1]
- `_inspect_db_readonly_cached` 202-235 [1]
- `_load_skill_status_index_cached` 238-265 [1]
- `_read_bytes_readonly` 268-280 [1]
- `_is_lock_contention` 283-288 [1]
- `_probe_lock_readonly` 291-333 [1]
- `_scan_job_hygiene_all` 336-372 [1]
- `_latest_activity_mtime` 375-403 [1]
- `_format_age` 406-413 [1]
- `_escape_like_prefix` 416-417 [1]
- `_chunks` 420-421 [1]
- `_inspect_db_readonly` 424-797 [2]
- `_inspect_collected_file` 800-827 [2]
- `_validate_checkpoint_light` 830-870 [2]
- `_inspect_agent_unit` 873-1274 [3]
  - `_verify_one` 1040-1047 [3]
- `_peek_return_envelope` 1277-1290 [3]
- `_inspect_inbox_readonly` 1293-1393 [3]
  - `_ensure_worker_loaded` 1317-1321 [3]
- `_build_idle_report` 1396-1428 [3]
- `_classify_health` 1431-1448 [4]
- `inspect_dispatch_health_with_context` 1451-1978 [4]
- `inspect_dispatch_health` 1981-1989 [5]

### `class _LoopbackHTTPServer` (1992-2008) [5]
- `__init__` 1996-2008 [5]

### `class _HealthRequestHandler` (2011-2140) [5]
- `log_message` 2015-2016 [5]
- `_send_bytes` 2018-2040 [5]
- `_send_json` 2042-2054 [5]
- `_validate_host_and_peer` 2056-2065 [5]
- `_reject_method` 2067-2077 [5]
- `do_POST` 2079-2080 [5]
- `do_PUT` 2082-2083 [5]
- `do_DELETE` 2085-2086 [5]
- `do_PATCH` 2088-2089 [5]
- `do_OPTIONS` 2091-2092 [5]
- `do_HEAD` 2094-2095 [5]
- `do_GET` 2097-2140 [5]

### `class DashboardHealthServer` (2143-2228) [5]
- `__init__` 2146-2155 [5]
- prop `host` 2157-2159 [5]
- prop `port` 2161-2165 [5]
- prop `url` 2167-2169 [5]
- prop `token` 2171-2173 [5]
- prop `is_running` 2175-2178 [5]
- `start` 2180-2200 [5]
- `stop` 2202-2221 [5]
- `__enter__` 2223-2225 [5]
- `__exit__` 2227-2228 [5]
