$tasks = Get-ScheduledTask | Where-Object { $_.TaskName -match 'Driver|Harness|Vision' }
foreach ($t in $tasks) {
    $actions = ($t.Actions | ForEach-Object { $_.Execute + " " + $_.Arguments }) -join " | "
    Write-Output ("TASK=" + $t.TaskName)
    Write-Output ("PATH=" + $t.TaskPath)
    Write-Output ("STATE=" + $t.State)
    Write-Output ("ACTIONS=" + $actions)
    Write-Output "---"
}
