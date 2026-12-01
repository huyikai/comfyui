# bootstrap.ps1 -- rebuild this ComfyUI runtime from scratch (created 2026-12-01, NOT yet exercised end-to-end)
# Reproduces: ComfyUI at locks/comfyui.commit, venv + requirements.lock, custom nodes at locks/nodes.lst,
# model library link (config/extra_model_paths.yaml), start.ps1 (with --listen) and the boot task.
[CmdletBinding()]
param(
    [string]$Root = 'D:\develop\comfyui',
    [string]$ModelLibrary = 'D:\develop\models',
    [string]$ComfyRepo = 'https://gitee.com/mirrors/ComfyUI.git',   # GitHub is unreachable from this network; gitee mirror is
    [string]$Python = 'python'                                       # needs Python 3.12 on PATH (same minor as locks/python-env.txt)
)
$ErrorActionPreference = 'Stop'
$commit = (Get-Content "$PSScriptRoot\locks\comfyui.commit").Trim()
Write-Host "==> clone ComfyUI @ $commit"
if (-not (Test-Path "$Root\ComfyUI")) { git clone $ComfyRepo "$Root\ComfyUI" }
git -C "$Root\ComfyUI" checkout $commit
Write-Host '==> venv + torch cu130 + locked requirements + sageattention'
if (-not (Test-Path "$Root\.venv\Scripts\python.exe")) { & $Python -m venv "$Root\.venv" }
$py = "$Root\.venv\Scripts\python.exe"
& $py -m pip install -U pip
& $py -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu130
& $py -m pip install -r "$PSScriptRoot\locks\requirements.lock"
& $py -m pip install sageattention        # needs CUDA build tools; see README
Write-Host '==> custom nodes (git ones at pinned commits; archive ones at recorded versions)'
foreach ($line in Get-Content "$PSScriptRoot\locks\nodes.lst") {
    if ($line -match '^#' -or -not $line.Trim()) { continue }
    $name, $repo, $ref = $line.Split('|')
    $dst = "$Root\ComfyUI\custom_nodes\$name"
    if ($repo -like '<no-git*') { Write-Warning "$name was installed from an archive (v$ref) -- install it manually at that version"; continue }
    if (-not (Test-Path $dst)) { git clone $repo $dst }
    git -C $dst checkout $ref
    if (Test-Path "$dst\requirements.txt") { & $py -m pip install -r "$dst\requirements.txt" }
}
Write-Host '==> model library + start script'
New-Item -ItemType Directory -Force "$Root\ComfyUI\models" | Out-Null
Copy-Item "$PSScriptRoot\config\extra_model_paths.yaml" "$Root\ComfyUI\extra_model_paths.yaml" -Force
Copy-Item "$PSScriptRoot\start.ps1" "$Root\start.ps1" -Force
Write-Host '==> boot task (starts 1 min after boot, no login needed)'
$action    = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File $Root\start.ps1"
$trigger   = New-ScheduledTaskTrigger -AtStartup; $trigger.Delay = 'PT1M'
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$settings.MultipleInstances = 'IgnoreNew'
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Highest
Register-ScheduledTask -TaskName 'ComfyUI' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Write-Host '==> done. Models are expected under' $ModelLibrary '(see config/extra_model_paths.yaml)'
