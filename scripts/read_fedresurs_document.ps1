param([Parameter(Mandatory=$true)][guid]$Guid)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$expected = "https://fedresurs.ru/biddings/" + $Guid.ToString("D")
$element = [System.Windows.Automation.AutomationElement]
$types = [System.Windows.Automation.ControlType]
$scope = [System.Windows.Automation.TreeScope]::Descendants
$condition = New-Object System.Windows.Automation.PropertyCondition($element::ControlTypeProperty, $types::Document)
$windows = $element::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
$found = @()
foreach ($window in $windows) {
    if ($window.Current.ClassName -ne "Chrome_WidgetWin_1") { continue }
    $process = Get-Process -Id $window.Current.ProcessId -ErrorAction SilentlyContinue
    if ($process.ProcessName -ne "chrome") { continue }
    foreach ($doc in $window.FindAll($scope, $condition)) {
        if ($doc.Current.IsOffscreen) { continue }
        $url = $doc.GetCurrentPropertyValue([System.Windows.Automation.ValuePattern]::ValueProperty)
        if ($url -cne $expected -and $url -cne "$expected/lots") { continue }
        $title = $doc.Current.Name
        $text = $doc.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(200001)
        if ($text.Length -gt 200000 -or $doc.Current.Name -cne $title -or $doc.GetCurrentPropertyValue([System.Windows.Automation.ValuePattern]::ValueProperty) -cne $url) { throw "Invalid or changed document" }
        $found += @{url=$url; title=$title; document=$text}
    }
}
if ($found.Count -ne 1) { throw "Expected one visible matching Chrome document" }
$found[0] | ConvertTo-Json -Compress
