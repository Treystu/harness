$ErrorActionPreference='SilentlyContinue'
"FREEBUFF_DESKTOP_STATE_PATH (User) = " + [Environment]::GetEnvironmentVariable('FREEBUFF_DESKTOP_STATE_PATH','User')
"FREEBUFF_DESKTOP_STATE_PATH (Machine) = " + [Environment]::GetEnvironmentVariable('FREEBUFF_DESKTOP_STATE_PATH','Machine')
"process env = " + $env:FREEBUFF_DESKTOP_STATE_PATH
""
"== search for runtimes\claude under profile and install root =="
$found = Get-ChildItem -Path 'C:\Users\SCM\AppData' -Recurse -Directory -Filter 'claude' -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match 'runtimes' }
if ($found) { $found | ForEach-Object { $_.FullName } } else { "NONE" }
""
"== any claude.exe under AppData now =="
$ex = Get-ChildItem -Path 'C:\Users\SCM\AppData' -Recurse -File -Filter 'claude.exe' -ErrorAction SilentlyContinue
if ($ex) { $ex | ForEach-Object { "$($_.FullName)  $($_.Length)" } } else { "NONE" }
""
"== desktop state json candidates =="
Get-ChildItem -Path 'C:\Users\SCM\AppData\Roaming\Freebuff' -Filter '*state*' -File -ErrorAction SilentlyContinue | ForEach-Object { "$($_.FullName)  $($_.Length)" }
