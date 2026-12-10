Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python|sampler|watch|driver' } | ForEach-Object {
    $start = $_.CreationDate
    [PSCustomObject]@{
        PID = $_.ProcessId
        Name = $_.Name
        CommandLine = $_.CommandLine
        CreationDate = $start
    }
} | Format-List
