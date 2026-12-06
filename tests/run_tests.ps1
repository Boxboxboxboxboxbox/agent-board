# Run the agent-board conformance suite.
#
#   .\run_tests.ps1
#   .\run_tests.ps1 -v
#   $env:AGENT_BOARD_SERVER = "node C:/path/to/server.mjs"; .\run_tests.ps1
#
# Exits 0 with a skip message when no server entrypoint exists yet.
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$py = $env:PYTHON
if (-not $py) {
    foreach ($candidate in @("python", "python3", "py")) {
        $command = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($command) { $py = $command.Source; break }
    }
}
if (-not $py) {
    Write-Error "no python3/python on PATH; set `$env:PYTHON to a python executable"
    exit 127
}

& $py -u test_agent_board.py @args
exit $LASTEXITCODE
