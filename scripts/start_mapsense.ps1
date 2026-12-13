﻿param([switch]$EnableWhuModel, [switch]$EnableDeepSeekGuide)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
$python=Join-Path $projectRoot '.venv\Scripts\python.exe'
$vite=Join-Path $projectRoot 'frontend\node_modules\vite\bin\vite.js'
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $vite)) { throw '缺少现有运行依赖，请查看 README.md。' }
$node=(Get-Command node -ErrorAction Stop).Source
$logDir=Join-Path $projectRoot 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$env:DEEPSEEK_TOOLS_ENABLED='false'
$env:DEEPSEEK_MODEL_ENABLED='false'
$env:MAPSENSE_GUIDE_OPT_IN=if ($EnableDeepSeekGuide) { '1' } else { '0' }
if (!$EnableDeepSeekGuide) { $env:EXTERNAL_MODEL_RULES_CONFIRMED='false' }
if (!$EnableWhuModel) {
 $env:WHU_AI_API_KEY=''; $env:BOCHA_API_KEY=''; $env:BRAVE_SEARCH_API_KEY=''; $env:TAVILY_API_KEY=''
}
if (!(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) {
 Start-Process -FilePath $python -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000' -WorkingDirectory (Join-Path $projectRoot 'backend') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDir 'launch_backend.out.log') -RedirectStandardError (Join-Path $logDir 'launch_backend.err.log')
}
if (!(Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue)) {
 Start-Process -FilePath $node -ArgumentList 'node_modules\vite\bin\vite.js','--host','127.0.0.1','--port','5173','--strictPort' -WorkingDirectory (Join-Path $projectRoot 'frontend') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDir 'launch_frontend.out.log') -RedirectStandardError (Join-Path $logDir 'launch_frontend.err.log')
}
$deadline=(Get-Date).AddSeconds(45)
do {
 try {
  $health=Invoke-RestMethod 'http://127.0.0.1:8000/api/health' -TimeoutSec 2
  $ui=Invoke-WebRequest 'http://127.0.0.1:5173/' -TimeoutSec 2 -UseBasicParsing
  if ($health.status -eq 'ok' -and $ui.StatusCode -eq 200) {
   Write-Host 'MapSense AI 已就绪：http://localhost:5173/'
   if (!$EnableWhuModel -and !$EnableDeepSeekGuide) { Write-Host '本次采用免付费调用模式。' }
   exit 0
  }
 } catch { }
 Start-Sleep -Milliseconds 500
} while ((Get-Date) -lt $deadline)
throw '启动未能在45秒内完成，请检查项目logs目录和端口占用。'
