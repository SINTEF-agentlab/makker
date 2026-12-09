# Install Makker on Windows:
#
#   powershell -ExecutionPolicy ByPass -c "irm https://sintef-agentlab.github.io/makker/install.ps1 | iex"
#
# It installs uv when there is none, installs Makker with it, and runs
# `makker setup`, which makes the machine ready and is the same for someone who
# installed by hand. Options go on to the setup when the script is run from a
# file: .\install.ps1 --yes --with jutuldarcy
#
# MAKKER_PACKAGE names what to install in place of the released package: a
# version (`makker==0.7.0`) or a checkout's folder.
$ErrorActionPreference = "Stop"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv, which installs Makker and the Python it runs on."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    # Where its installer puts it, in the installer's own order.
    if ($env:UV_INSTALL_DIR) { $uvBin = $env:UV_INSTALL_DIR }
    elseif ($env:XDG_BIN_HOME) { $uvBin = $env:XDG_BIN_HOME }
    elseif ($env:XDG_DATA_HOME) { $uvBin = Join-Path $env:XDG_DATA_HOME "..\bin" }
    else { $uvBin = "$HOME\.local\bin" }
    $env:Path = "$uvBin;$env:Path"
}

# No release older than the first whose `makker setup` is the one run below.
$package = if ($env:MAKKER_PACKAGE) { $env:MAKKER_PACKAGE } else { "makker>=0.7" }
# On a Python every dependency has wheels for: the newest one uv would pick
# can lack some, which then need a compiler to build.
uv tool install --upgrade --compile-bytecode --python ">=3.12,<3.15" $package
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& (Join-Path (uv tool dir --bin) "makker.exe") setup @args
exit $LASTEXITCODE
