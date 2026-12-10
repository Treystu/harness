$start = [datetime]::Parse("2026-11-29T15:10:00")
$end   = [datetime]::Parse("2026-11-30T16:10:00")
Get-WinEvent -FilterHashtable @{LogName='Application'; StartTime=$start; EndTime=$end} -ErrorAction SilentlyContinue |
  Where-Object { $_.ProviderName -match 'Application Error|Windows Error Reporting|.NET Runtime' } |
  Select-Object TimeCreated, ProviderName, Id, @{n='msg';e={($_.Message -replace "`r?`n"," ").Substring(0,[Math]::Min(600,($_.Message -replace "`r?`n"," ").Length))}} |
  Format-List | Out-String -Width 400
