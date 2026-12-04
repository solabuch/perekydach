# Перекидач → нетбук: пакує код, кладе в ~/.local/share/perekydach/app і запускає netbook/setup.sh (без sudo).
# Повторний запуск = оновлення. -Test – ще й прогнати тести на нетбуці.
param([switch]$Test)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$tar = Join-Path $env:TEMP 'perekydach.tgz'

tar.exe -czf $tar -C $root --exclude __pycache__ perekydach tests netbook
if ($LASTEXITCODE) { throw 'tar не спрацював' }
scp -q $tar nb:/tmp/perekydach.tgz
if ($LASTEXITCODE) { throw 'scp не спрацював' }
Remove-Item $tar

ssh nb 'set -e; app=~/.local/share/perekydach/app; mkdir -p $app; tar -xmzf /tmp/perekydach.tgz -C $app; rm /tmp/perekydach.tgz; bash $app/netbook/setup.sh'
if ($LASTEXITCODE) { throw 'setup.sh на нетбуці не спрацював' }

if ($Test) {
    ssh nb 'cd ~/.local/share/perekydach/app && ../venv/bin/python -m unittest discover -s tests 2>&1 | tail -4'
}
