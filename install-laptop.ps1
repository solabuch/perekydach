# Перекидач на ноуті: venv з Python 3.13, залежності, ярлик в «Автозавантаженні», запуск.
# Повторний запуск безпечний: venv і ярлик перезаписуються, другий екземпляр програми сам виходить.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$venv = Join-Path $root '.venv'

if (-not (Test-Path "$venv\Scripts\python.exe")) {
    & "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -m venv $venv
}
& "$venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r "$root\requirements.txt"
if ($LASTEXITCODE) { throw 'pip не спрацював' }

$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Перекидач.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = "$venv\Scripts\pythonw.exe"
$s.Arguments = '-m perekydach'
$s.WorkingDirectory = $root
$s.Description = 'Перекидач: текст і фото між ноутом і нетбуком'
$s.Save()
"ярлик: $lnk"

Start-Process -FilePath "$venv\Scripts\pythonw.exe" -ArgumentList '-m perekydach' -WorkingDirectory $root
'запущено – значок у треї (може сховатися під стрілкою ^)'
