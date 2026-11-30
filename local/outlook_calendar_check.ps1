# Outlook 日历「刷新触发同步」检查脚本（2026-11-30）
# 由 Windows 计划任务 OutlookCalWatch 每 1 分钟运行：
#   1. GET /api/hrd/calendar/sync-request 查 pending 标记（页面刷新时前端打标）
#   2. 有 pending 且本轮未处理过该 rid -> 调用 outlook_calendar_bridge.ps1 抓 Outlook 并推送
#   3. 推送成功 -> POST ack 清除标记；失败 -> 保留标记，下分钟重试
# 本机无 Outlook/网络异常时静默退出（不打扰用户），错误写日志。
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$CHECK_URL = 'https://xgrow.me/api/hrd/calendar/sync-request'
$SECRET    = 'hrd-workbench-sync-v1:Bohai228'
$LOG_FILE  = Join-Path $PSScriptRoot 'outlook_watch.log'
$LAST_FILE = Join-Path $PSScriptRoot 'outlook_watch_last_rid.txt'

# --- derive token (same algorithm as workbench/bridge) ---
$sha = [System.Security.Cryptography.SHA256]::Create()
$tok = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($SECRET)) | ForEach-Object { $_.ToString('x2') })
$HDR = @{ 'X-HRD-Token' = $tok }

function Log($msg) {
    $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  ' + $msg
    Write-Output $line
    Add-Content -Path $LOG_FILE -Value $line -Encoding UTF8
}

try {
    $req = Invoke-RestMethod -Uri $CHECK_URL -Headers $HDR -TimeoutSec 20
    if ($null -eq $req -or -not $req.ok -or -not $req.pending) { exit 0 }

    $rid = [string]$req.requested_at
    if ([string]::IsNullOrWhiteSpace($rid)) { exit 0 }

    # 已成功处理过同一 rid 则不重复抓（桥接脚本 ack 失败时会走到这里）
    $last = ''
    if (Test-Path $LAST_FILE) { $last = (Get-Content $LAST_FILE -Raw).Trim() }
    if ($last -eq $rid) { exit 0 }

    Log ("pending request " + $rid + " -> running bridge")
    $bridge = Join-Path $PSScriptRoot 'outlook_calendar_bridge.ps1'
    & $bridge 2>&1 | ForEach-Object { Log ('  bridge: ' + $_) }
    if ($LASTEXITCODE -ne 0 -and $null -ne $LASTEXITCODE) {
        Log ("bridge failed (exit=" + $LASTEXITCODE + "); keeping pending for retry")
        exit 1
    }

    # ack：用 GET query 参数（避免 PS 5.1 POST body 序列化在某些会话下变空的问题）
    $ackUri = $CHECK_URL + '?action=ack&requested_at=' + [uri]::EscapeDataString($rid)
    $ack = Invoke-RestMethod -Uri $ackUri -Headers $HDR -TimeoutSec 20
    Log ("ack response: ok=" + $ack.ok + " acked=" + $ack.acked + " pending=" + $ack.pending)
    if ($ack.ok -and $ack.acked) {
        [System.IO.File]::WriteAllText($LAST_FILE, $rid)
        Log ("ack ok -> sync request " + $rid + " cleared")
    } else {
        Log "ack not applied; will retry"
    }
}
catch {
    Log ('ERROR: ' + $_.Exception.Message)
    exit 1
}
