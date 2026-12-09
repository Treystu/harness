$out = 'C:\Users\SCM\evidence\claude-removal-2026-12-09\drive_scan_after.txt'
$t0 = Get-Date
"WHOLE-DRIVE SCAN START $($t0.ToString('o'))" | Out-File -FilePath $out -Encoding utf8
$hits = @()
foreach ($root in @('C:\')) {
  Get-ChildItem -LiteralPath $root -Recurse -Force -File -Filter 'claude*' -ErrorAction SilentlyContinue | ForEach-Object {
    $hits += ("FILE {0} | {1} bytes | created {2} | modified {3}" -f $_.FullName, $_.Length, $_.CreationTime.ToString('o'), $_.LastWriteTime.ToString('o'))
    Write-Host ("HIT " + $_.FullName)
  }
  Get-ChildItem -LiteralPath $root -Recurse -Force -File -Filter '*claude*.exe' -ErrorAction SilentlyContinue | ForEach-Object {
    $s = ("EXE {0} | {1} bytes | created {2}" -f $_.FullName, $_.Length, $_.CreationTime.ToString('o'))
    if ($hits -notcontains $s) { $hits += $s }
    Write-Host ("EXEHIT " + $_.FullName)
  }
}
$t1 = Get-Date
"SCAN END $($t1.ToString('o')) elapsed=$([math]::Round(($t1-$t0).TotalMinutes,2)) min" | Out-File -FilePath $out -Encoding utf8 -Append
"COUNT=$($hits.Count)" | Out-File -FilePath $out -Encoding utf8 -Append
$hits | Out-File -FilePath $out -Encoding utf8 -Append
"SCAN DONE"
