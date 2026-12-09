$ErrorActionPreference='SilentlyContinue'
$log = 'C:\Users\SCM\evidence\claude-removal-2026-12-08\readback\12_version_store_amend.txt'
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
function W($t) { $t | Tee-Object -FilePath $log -Append }

$dir = 'C:\Users\SCM\.local\share\claude\versions'
W "=== VERSION STORE AMEND $(Get-Date -Format o) ==="
W "Why this run exists: the first inventory matched 'claude*' names and *.exe. This store holds extensionless files named for the version, so the first pass missed them."
W "Source that named the store: #1064 A8 receipt, table row 'Version store'."
W ""
$rows = @()
$files = @()
foreach ($f in @('2.1.289','2.1.290','2.1.300')) {
  $p = Join-Path $dir $f
  if (Test-Path $p) {
    $i = Get-Item -Force $p
    $h = (Get-FileHash -Algorithm SHA256 -Path $p).Hash
    $rows += [pscustomobject]@{ path=$p; size=$i.Length; sha256=$h; modified_utc=$i.LastWriteTimeUtc.ToString('o'); created_utc=$i.CreationTimeUtc.ToString('o') }
    W ("FOUND  {0} | {1} bytes | sha256={2} | modified_utc={3}" -f $p, $i.Length, $h, $i.LastWriteTimeUtc.ToString('o'))
    $files += $p
  } else { W "ABSENT $p" }
}
$sum = ($rows | Measure-Object -Property size -Sum).Sum
W ("store total = {0} bytes across {1} files" -f $sum, @($rows).Count)
[pscustomobject]@{ captured=(Get-Date -Format o); dir=$dir; store_total_bytes=$sum; files=$rows } |
  ConvertTo-Json -Depth 5 | Set-Content -Path 'C:\Users\SCM\evidence\claude-removal-2026-12-08\12_version_store.json' -Encoding UTF8
W ""
W "== delete =="
foreach ($p in $files) {
  Remove-Item -LiteralPath $p -Force
  if (Test-Path $p) { W "DELETE $p -> STILL PRESENT" } else { W "DELETE $p -> removed" }
}
foreach ($d in @($dir, 'C:\Users\SCM\.local\share\claude')) {
  if (Test-Path $d) {
    $left = @(Get-ChildItem -LiteralPath $d -Force)
    if ($left.Count -eq 0) { Remove-Item -LiteralPath $d -Force; W "RMDIR $d -> empty, removed" }
    else { W ("RMDIR {0} -> KEPT, holds {1}: {2}" -f $d, $left.Count, (($left | ForEach-Object { $_.Name }) -join ', ')) }
  } else { W "RMDIR $d -> already absent" }
}
W ""
W "== read back =="
foreach ($f in @('2.1.289','2.1.290','2.1.300')) {
  $p = Join-Path $dir $f
  W ("{0} Test-Path -> {1}" -f $p, (Test-Path -LiteralPath $p))
}
W ("cmd dir `"$dir`" -> " + ((& cmd /c "dir /a `"$dir`"" 2>&1) -join ' / '))
W ("claude.exe anywhere under C:\Users\SCM : " + $(if (@(Get-ChildItem -Path 'C:\Users\SCM' -Recurse -File -Filter 'claude.exe' -Force -ErrorAction SilentlyContinue).Count -eq 0) { 'NONE' } else { 'SOME' }))
W ("re-scan .local for executables over 100 MB: " + $(if (@(Get-ChildItem -Path 'C:\Users\SCM\.local' -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 100MB }).Count -eq 0) { 'NONE' } else { (@(Get-ChildItem -Path 'C:\Users\SCM\.local' -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 100MB }) | ForEach-Object { $_.FullName }) -join ' ; ' }))
W "=== AMEND END $(Get-Date -Format o) ==="
