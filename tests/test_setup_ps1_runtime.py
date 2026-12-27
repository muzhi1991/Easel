"""Run installer helpers with synthetic commands, never the installation itself."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / 'setup.ps1'


def ps_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def probe(shell, tmp_path, body):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip(f'{shell} is unavailable')
    source = SETUP.read_text(encoding='utf-8-sig')
    prefix = source[:source.index('# Write-Host "`nEasel · Windows 安装向导"')]
    script = tmp_path / 'installer-probe.ps1'
    script.write_text(prefix + '\n$script:CurrentStepIndex=$null\n'
                      '[Console]::OutputEncoding=[Text.Encoding]::UTF8\n'
                      '$OutputEncoding=[Console]::OutputEncoding\n' + body, encoding='utf-8-sig')
    result = subprocess.run([executable, '-NoLogo', '-NoProfile', '-NonInteractive',
                             '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = [line[5:] for line in result.stdout.splitlines() if line.startswith('JSON:')]
    assert len(lines) == 1, result.stdout + result.stderr
    return json.loads(lines[0])


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_capture_preserves_native_argv_and_exit_code(shell, tmp_path):
    args = ['', 'space value', 'quote"inside', 'path with space\\', 'a\\\\"b', '中文', 'literal $(x)&%PATH%']
    code = 'import json,sys;print(json.dumps(sys.argv[1:],ensure_ascii=False));sys.stderr.write("stderr-marker");sys.exit(7)'
    command = '@(' + ','.join(ps_literal(x) for x in ['-c', code, *args]) + ')'
    result = probe(shell, tmp_path, f'''
$script:TuiEnabled=$true
function Update-TuiDetailsFromKeys {{ return $false }}
$r=Invoke-TuiProcessCapture {ps_literal(sys.executable)} {command}
Write-Output ('JSON:' + (ConvertTo-Json -InputObject $r -Depth 8 -Compress))
''')
    assert result['Code'] == 7 and result['Ok'] is False
    assert json.loads(result['Stdout']) == args
    assert result['Stderr'] == 'stderr-marker'


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_capture_drains_both_streams_before_writing_stdin(shell, tmp_path):
    code = 'import sys;sys.stdout.write("o"*100000);sys.stdout.flush();sys.stderr.write("e"*100000);sys.stderr.flush();value=sys.stdin.read();print("stdin="+value)'
    result = probe(shell, tmp_path, f'''
$script:TuiEnabled=$true
function Update-TuiDetailsFromKeys {{ return $false }}
$r=Invoke-TuiProcessCapture {ps_literal(sys.executable)} @('-c',{ps_literal(code)}) 'input-marker'
Write-Output ('JSON:' + (ConvertTo-Json -InputObject @{{ok=$r.Ok;tail=$r.Stdout.Substring(100000);err=$r.Stderr.Length}} -Compress))
''')
    assert result['ok'] is True and result['err'] == 100000
    assert result['tail'].replace('\r\n', '\n') == 'stdin=input-marker\n'


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_progress_preserves_logs_for_success_failure_and_retry(shell, tmp_path):
    code = 'import os,sys;print("cwd="+os.getcwd());print("stdout-marker 中文");sys.stderr.write("stderr-marker 中文");sys.exit(int(sys.argv[1]))'
    result = probe(shell, tmp_path, f'''
$script:TuiEnabled=$true
function Update-TuiDetailsFromKeys {{ return $false }}
$script:InstallLogDir={ps_literal(tmp_path / 'logs')}
$passed=Invoke-WithProgress 'same label' {ps_literal(sys.executable)} @('-c',{ps_literal(code)},'0') {ps_literal(tmp_path)}
$failed=Invoke-WithProgress 'same label' {ps_literal(sys.executable)} @('-c',{ps_literal(code)},'3') {ps_literal(tmp_path)}
$files=@(Get-ChildItem $script:InstallLogDir)
Write-Output ('JSON:' + (ConvertTo-Json -InputObject @{{passed=$passed;failed=$failed;files=@($files.FullName);decoded=@($files | ForEach-Object {{[string]::Join("`n", [string[]]@(Read-InstallLogTail $_.FullName))}})}} -Compress))
''')
    assert result['passed'] is True and result['failed'] is False
    assert len(result['files']) == 4
    assert all('中文' in value for value in result['decoded'])
    for name in result['files']:
        text = Path(name).read_text(encoding='utf-8')
        assert ('stderr-marker' in text) if '.err.' in name else ('stdout-marker' in text and str(tmp_path) in text)


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_capture_failure_cleans_up_started_process(shell, tmp_path):
    pid_file = tmp_path / 'pid'
    code = f'import os,time;from pathlib import Path;Path({str(pid_file)!r}).write_text(str(os.getpid()));time.sleep(30)'
    result = probe(shell, tmp_path, f'''
$script:TuiEnabled=$true
$script:CurrentStepIndex='1/8'
function Update-TuiDetailsFromKeys {{
    $end=(Get-Date).AddSeconds(3)
    while (-not (Test-Path {ps_literal(pid_file)}) -and (Get-Date) -lt $end) {{ Start-Sleep -Milliseconds 20 }}
    throw 'synthetic cancellation'
}}
try {{ $null=Invoke-TuiProcessCapture {ps_literal(sys.executable)} @('-c',{ps_literal(code)}) }} catch {{}}
$alive=$false
if (Test-Path {ps_literal(pid_file)}) {{ $alive=($null -ne (Get-Process -Id ([int](Get-Content {ps_literal(pid_file)})) -ErrorAction SilentlyContinue)) }}
Write-Output ('JSON:' + (ConvertTo-Json -InputObject @{{alive=$alive}} -Compress))
''')
    assert pid_file.exists(), 'the synthetic command must have started'
    assert result['alive'] is False


@pytest.mark.skipif(os.name != 'nt', reason='Windows native command shim')
@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_capture_executes_windows_cmd_shim(shell, tmp_path):
    shim = tmp_path / 'shim with spaces.cmd'
    shim.write_text('@echo off\r\necho shim-marker\r\nexit /b 7\r\n', encoding='ascii')
    result = probe(shell, tmp_path, f'''
$script:TuiEnabled=$true
function Update-TuiDetailsFromKeys {{ return $false }}
$r=Invoke-TuiProcessCapture {ps_literal(shim)} @('argument with spaces')
Write-Output ('JSON:' + (ConvertTo-Json -InputObject $r -Compress))
''')
    assert result['Code'] == 7 and result['Ok'] is False
    assert 'shim-marker' in result['Stdout']


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_ci_forces_plain_tui_and_report_keeps_failure(shell, tmp_path):
    result = probe(shell, tmp_path, f'''
$env:CI='true'
Initialize-Tui
$script:InstallReportPath={ps_literal(tmp_path / 'report.json')}
Write-InstallReport 'synthetic failure'
$r=Get-Content $script:InstallReportPath -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Output ('JSON:' + (ConvertTo-Json -InputObject @{{tui=$script:TuiEnabled;fatal=$r.fatal}} -Compress))
''')
    assert result == {'tui': False, 'fatal': 'synthetic failure'}


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_gateway_wait_stops_on_elapsed_budget(shell, tmp_path):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip(f'{shell} is unavailable')
    source = (ROOT / 'scripts/gateway.ps1').read_text(encoding='utf-8-sig')
    start = source.index('        $ready = $false', source.index("    'start' {"))
    end = source.index('        if ($ready) {', start)
    code = source[start:end]
    script = tmp_path / 'gateway-budget.ps1'
    script.write_text("$GatewayStartTimeoutSec=1\n"
                      "function Test-Gateway { Start-Sleep -Milliseconds 700; return $false }\n"
                      "$total=[Diagnostics.Stopwatch]::StartNew()\n" + code +
                      "\nWrite-Output ('JSON:' + (ConvertTo-Json -InputObject @{seconds=$total.Elapsed.TotalSeconds;ready=$ready} -Compress))\n",
                      encoding='utf-8-sig')
    result = subprocess.run([executable, '-NoProfile', '-NonInteractive', '-File', str(script)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    value = json.loads(next(line[5:] for line in result.stdout.splitlines() if line.startswith('JSON:')))
    assert value['ready'] is False and value['seconds'] < 2


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
@pytest.mark.parametrize('tui', [True, False])
def test_machine_output_excludes_python_warnings(shell, tmp_path, tui):
    source = SETUP.read_text(encoding='utf-8-sig')
    assert '$seedResult.Stdout | ConvertFrom-Json' in source
    assert 'Get-NormalizedLines $workspaceResult.Stdout' in source
    assert source.count('Get-NormalizedLines $planResult.Stdout') == 2
    result = probe(shell, tmp_path, f"""
$Python={ps_literal(sys.executable)}
$script:TuiEnabled=${str(tui).lower()}
function Update-TuiDetailsFromKeys {{ return $false }}
$seedResult=Invoke-PythonStdinCapture 'import sys,json;print(json.dumps(dict(ok=42)));print("warning",file=sys.stderr)' @('-')
$seed=$seedResult.Stdout | ConvertFrom-Json
$workspaceResult=Invoke-NativeCapture $Python @('-c', "import sys;print('real path');print('wrong path',file=sys.stderr)")
$workspace=Get-NormalizedLines $workspaceResult.Stdout | Select-Object -Last 1
Write-Output ('JSON:' + (ConvertTo-Json -Compress -InputObject @{{value=$seed.ok;path=$workspace;warning=$seedResult.Stderr}}))
""")
    assert result['value'] == 42 and result['path'] == 'real path'
    assert 'warning' in result['warning']


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_no_change_diagnostics_and_plain_provider_defaults(shell, tmp_path):
    result = probe(shell, tmp_path, f"""
$script:TuiEnabled=$false
$env:TEMP={ps_literal(tmp_path)}
function Test-OpenClawSupport {{ return $true }}
function Invoke-OpenClawRaw {{
    return Invoke-NativeCapture {ps_literal(sys.executable)} @('-c', "import sys;print('No change');print('warning',file=sys.stderr)")
}}
Set-OpenClawConfig 'test' 'value'
Set-OpenClawConfigBatch @(@{{ path='models.test'; value='ok' }})
[void](Set-OpenClawConfigQuiet 'test' 'value')
function Read-Secret {{ return 'test' }}
function Read-Host {{ return '' }}
$file=Join-Path $env:TEMP 'test.env'
Save-ProviderInput 0 $file
Save-ProviderInput 1 $file
Write-Output ('JSON:' + (ConvertTo-Json -Compress -InputObject @{{changed=$script:OpenClawConfigChanged;env=(Get-Content $file -Raw)}}))
""")
    assert result['changed'] is False
    for pair in ('OPENAI_BASE_URL=https://api.openai.com/v1', 'OPENAI_MODEL=gpt-4o',
                 'CLAUDE_MODEL=anthropic/claude-sonnet-4-6'):
        assert pair in result['env']


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
@pytest.mark.parametrize('mode', ['empty', 'candidate-only', 'listener-only', 'multiple', 'other-port', 'wrong-pid', 'changed', 'netstat-other', 'netstat-ok', 'ok',
                                  'cim-query', 'cim-recheck', 'netstat-error', 'netstat-missing'])
def test_gateway_only_stops_verified_listener(shell, mode, tmp_path):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip(f'{shell} unavailable')
    source = (ROOT / 'scripts/gateway.ps1').read_text(encoding='utf-8-sig')
    helpers = source[source.index('function Test-EaselGatewayCommand'):]
    script = tmp_path / 'listener.ps1'
    script.write_text(r"""
$ErrorActionPreference='Stop'
$ProfileName='easel'
$Port=37289
$mode=$env:TEST_MODE
$ConfigDir=$PSScriptRoot
$GatewayStartTimeoutSec=120
function Start-Sleep {}
function Test-Gateway { return (Test-Path "$PSScriptRoot/started") }
function Start-Process { Set-Content -Path "$PSScriptRoot/started" -Value "start" }
$script:reads=0
function Get-CimInstance {
    if ($mode -eq 'cim-query' -or ($mode -eq 'cim-recheck' -and $script:reads)) { throw 'CIM unavailable' }
    if ($mode -in 'empty','listener-only') { return }
    if ($mode -eq 'multiple') { [pscustomobject]@{ProcessId=456;CreationDate=41;CommandLine='node openclaw --profile easel gateway run'} }
    [pscustomobject]@{ProcessId=123;CreationDate=42;CommandLine='node openclaw --profile easel gateway run'}
}
function Get-NetTCPConnection {
    param($LocalPort, $State)
    if ($mode -like 'netstat-*') { throw 'no NetTCPIP' }
    if ($LocalPort -ne 37289 -or $State -ne 'Listen') { throw 'invalid filter' }
    if ($mode -in 'empty','candidate-only') { return }
    $script:reads++
    $owner=123
    if ($mode -eq 'wrong-pid' -or ($mode -eq 'changed' -and $script:reads -gt 1)) { $owner=234 }
    $actualPort=37289
    if ($mode -eq 'other-port') { $actualPort=39001 }
    [pscustomobject]@{LocalPort=$actualPort;State='Listen';OwningProcess=$owner}
}
function netstat.exe {
    if ($mode -eq 'netstat-missing') { throw 'netstat unavailable' }
    if ($mode -eq 'netstat-error') { $global:LASTEXITCODE=1; return }
    $global:LASTEXITCODE=0
    '  TCP 127.0.0.1:39001 0.0.0.0:0 LISTENING 123'
    '  TCP 127.0.0.1:137289 0.0.0.0:0 LISTENING 123'
    '  TCP 127.0.0.1:12345 127.0.0.1:37289 ESTABLISHED 123'
    if ($mode -eq 'netstat-ok') { '  TCP [::1]:37289 [::]:0 LISTENING 123' }
}
function Stop-Process { param($Id,[switch]$Force) Set-Content -Path "$PSScriptRoot/killed" -Value $Id }
""" + helpers, encoding='utf-8-sig')
    r = subprocess.run([executable, '-NoProfile', '-NonInteractive', '-File', str(script), 'restart'],
                       env=dict(os.environ, TEST_MODE=mode),
                       capture_output=True, text=True, errors='replace', timeout=15)
    killed = tmp_path / 'killed'
    started = tmp_path / 'started'
    if mode in ('empty', 'ok', 'netstat-ok'):
        assert r.returncode == 0 and started.exists(), r.stdout + r.stderr
        if mode == 'empty':
            assert not killed.exists()
        else:
            assert killed.read_text().strip() == '123'
    else:
        assert r.returncode == 3 and not killed.exists() and not started.exists(), r.stdout + r.stderr
        assert ('easel' if mode == 'multiple' else '37289') in r.stderr + r.stdout


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_changed_detector_matches_quiet_and_display_paths(shell, tmp_path):
    result = probe(shell, tmp_path, """
$script:TuiEnabled=$false
function Add-TuiMessage {}
$checks=foreach ($text in @('', 'No change', "No change`r`nChanged")) {
    $script:TuiEnabled=$false
    $plainResult=Write-NativeOutput $text 'warning'
    $script:TuiEnabled=$true
    $tuiResult=Write-NativeOutput $text 'warning'
    $quiet=Test-OpenClawConfigChanged @(Get-NormalizedLines $text)
    @($plainResult,$tuiResult,$quiet)
}
Write-Output ('JSON:' + (ConvertTo-Json -Compress -InputObject $checks))
""")
    assert result == [True]*3 + [False]*3 + [True]*3


@pytest.mark.parametrize('shell', ['powershell', 'pwsh'])
def test_gateway_reads_python_start_budget(shell, tmp_path):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip(f'{shell} unavailable')
    source = (ROOT / 'scripts/gateway.ps1').read_text(encoding='utf-8-sig')
    probe = source[source.index('function Invoke-NativeCapturePS'):source.index('function Test-EaselGatewayCommand')]
    script = tmp_path / 'budget.ps1'
    script.write_text(f"$ErrorActionPreference='Stop'\n$Root={ps_literal(ROOT)}\n" + probe.replace(
        '$pyExe, $pyPre = Get-EaselPython', f'$pyExe={ps_literal(sys.executable)}\n$pyPre=@()'
    ) + 'Write-Output "$Port/$GatewayStartTimeoutSec"', encoding='utf-8-sig')
    for setting, expected in [('000157', 157), ('1_5', 120)]:
        result = subprocess.run([executable, '-NoProfile', '-NonInteractive', '-File', str(script)],
                                env=dict(os.environ, EASEL_GATEWAY_START_TIMEOUT_SEC=setting,
                                         EASEL_GATEWAY_PORT='37289'), timeout=15, capture_output=True, text=True)
        assert result.returncode == 0 and result.stdout.strip() == f'37289/{expected}', result

    for command in ('raise SystemExit(9)', 'print(37289)', 'print(37289, 0)', 'print(37289, None)'):
        broken = tmp_path / 'broken.ps1'
        broken.write_text(script.read_text(encoding='utf-8-sig').replace(
            'print(resolve_gateway_port(), gateway_start_timeout())', command), encoding='utf-8-sig')
        result = subprocess.run([executable, '-NoProfile', '-NonInteractive', '-File', str(broken)],
                                timeout=15, capture_output=True, text=True, errors='replace')
        assert result.returncode != 0 and 'gateway' in result.stderr, result
