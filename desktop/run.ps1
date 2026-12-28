param(
    [Parameter(Mandatory)][string]$GameDir,
    [Parameter(Mandatory)][string]$GameJar,
    [Parameter(Mandatory)][string]$UiJar,
    [string]$Java = 'java'
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$game = (Resolve-Path -LiteralPath $GameDir).Path
$bundle = (Resolve-Path -LiteralPath $GameJar).Path
$build = Join-Path $PSScriptRoot '../build'
$classes = New-Item -ItemType Directory -Force "$build/classes"
$plugins = New-Item -ItemType Directory -Force "$build/plugins"
$sources = Get-ChildItem -Recurse -File "$PSScriptRoot/src" -Filter *.java
javac -encoding UTF-8 -cp $bundle -d $classes.FullName $sources.FullName
jar --create --file "$plugins/rw-ai.jar" -C "$PSScriptRoot/resources" .
Copy-Item -LiteralPath $UiJar -Destination "$plugins/MaterialDesign.jar" -Force
$classpath = $classes.FullName,$bundle,"$game/libs/*" -join [IO.Path]::PathSeparator
Push-Location -LiteralPath $game
try {
    & $Java '--enable-native-access=ALL-UNNAMED' '-Drw.ui=ai-agent' -cp $classpath kim.der.relaycn.rwai.DesktopMain $plugins.FullName
} finally {
    Pop-Location
}
