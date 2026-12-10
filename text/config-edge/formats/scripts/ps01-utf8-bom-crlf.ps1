#Requires -Version 5.1
param(
    [string]$Image = "disk.vhdx",
    [switch]$Strict
)
$ErrorActionPreference = 'Stop'
$dash = "—"
$name = 'Résumé'
$literal = @'
No $expansion here — single-quoted here-string
'@
$expanded = @"
Image: $Image `t tab
"@
Write-Host "$name $dash $literal"
