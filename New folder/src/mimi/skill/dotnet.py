"""Single offline .NET match batch. The command never interpolates user data."""
import base64
import json
import shutil
import subprocess

from mimi.progress import ProgressReporter, get_progress

SENTINEL = "かな►％"
TIMEOUT_MS = 250
DEADLINE = 60
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$utf = [Text.UTF8Encoding]::new($false,$true)
$data = $utf.GetString([Convert]::FromBase64String([Console]::In.ReadToEnd())) | ConvertFrom-Json
$limit = [TimeSpan]::FromMilliseconds($data.ms)
$rows = foreach ($c in $data.cases) {
    $m = [regex]::Match($c.text,$c.pattern,[Text.RegularExpressions.RegexOptions]::None,$limit)
    $groups = @(for ($i=1; $i -lt $m.Groups.Count; $i++) { $m.Groups[$i].Value })
    $value = if ($m.Success) { $m.Result($c.replacement) } else { $null }
    @{id=$c.id; success=$m.Success; index=$m.Index; length=$m.Length; groups=$groups; value=$value}
}
$out = @{echo=$data.echo; runtime=[Environment]::Version.ToString()
         version=$PSVersionTable.PSVersion.ToString(); rows=@($rows)}
[Console]::Out.Write([Convert]::ToBase64String($utf.GetBytes(($out | ConvertTo-Json -Depth 8 -Compress))))
"""


def run_batch(cases, *, progress: ProgressReporter | None = None):
    host = shutil.which("pwsh") or shutil.which("powershell")
    if not host:
        raise ValueError("NO_DOTNET_HOST")
    payload = dict(echo=SENTINEL, cases=cases, ms=TIMEOUT_MS)
    cmd = base64.b64encode(SCRIPT.encode("utf-16le")).decode("ascii")
    prog = get_progress(progress)
    with prog.stage(f"Verifying .NET skill regexes ({len(cases)} checks)"):
        result = subprocess.run(
            [host, "-NoProfile", "-NonInteractive", "-EncodedCommand", cmd],
            input=base64.b64encode(json.dumps(payload, ensure_ascii=False).encode()),
            capture_output=True, check=True, timeout=DEADLINE,
        )
    data = json.loads(base64.b64decode(result.stdout.strip(), validate=True).decode("utf-8"))
    if not isinstance(data, dict) or data.get("echo") != SENTINEL:
        raise ValueError("TRANSPORT")
    rows = data.get("rows")
    if not isinstance(rows, list) or len(rows) != len(cases):
        raise ValueError("INCOMPLETE")
    for row, case in zip(rows, cases, strict=True):
        if (not isinstance(row, dict) or row.get("id") != case["id"]
                or type(row.get("success")) is not bool or type(row.get("index")) is not int
                or type(row.get("length")) is not int or not isinstance(row.get("groups"), list)
                or "value" not in row):
            raise ValueError("BAD_RESULT")
    if not all(isinstance(data.get(k), str) and data[k] for k in ("version", "runtime")):
        raise ValueError("NO_VERSION")
    return dict(data, host=host, ms=TIMEOUT_MS, deadline=DEADLINE)
