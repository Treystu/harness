$tasks = Get-ScheduledTask | Where-Object { $_.TaskName -match 'Driver|Harness|Vision' }
foreach ($t in $tasks) {
    $actions = ($t.Actions | ForEach-Object { $_.Execute + " " + $_.Arguments }) -join " | "
    [PSCustomObject]@{
        TaskName = $t.TaskName
        TaskPath = $t.TaskPath
        State    = $t.State
        Actions  = $actions
    }
}
