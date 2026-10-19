param(
    [Parameter(Mandatory = $true)][string] $Python,
    [Parameter(Mandatory = $true)][string] $ModelDirectory,
    [string] $OutputDirectory = 'build-speed-evidence/confirmation'
)

$ErrorActionPreference = 'Stop'
$repoTask = (Resolve-Path (Join-Path $PSScriptRoot '../../..')).Path
Push-Location $repoTask
try {
    New-Item -ItemType Directory -Force $OutputDirectory | Out-Null
    $beforeTask = 'build-speed-evidence/baseline/llama-server.exe'
    $afterTask = 'build-benchmark-new/bin/Release/llama-server.exe'
    $qwenTask = Join-Path $ModelDirectory 'qwen2.5-1.5b-instruct-q4_k_m.gguf'
    $phiTask = Join-Path $ModelDirectory 'Phi-3.5-mini-instruct-Q4_K_M.gguf'
    $editTask = Get-Content (Join-Path $PSScriptRoot 'editing-prompt.txt') -Raw
    $experimentsTask = @(
        @{ Name = 'qwen-standard'; Model = $qwenTask; Baseline = $beforeTask; Pairs = 12; Seed = 20261019; Tokens = 64; Concurrency = '1,4'; Extra = '[]' },
        @{ Name = 'qwen-editing'; Model = $qwenTask; Baseline = $afterTask; Pairs = 12; Seed = 20261020; Tokens = 256; Concurrency = '1'; Extra = '["--spec-type","ngram-simple"]'; Prompt = $editTask },
        @{ Name = 'phi-standard'; Model = $phiTask; Baseline = $beforeTask; Pairs = 8; Seed = 20261021; Tokens = 64; Concurrency = '1,4'; Extra = '[]' },
        @{ Name = 'qwen-ngram-control'; Model = $qwenTask; Baseline = $afterTask; Pairs = 8; Seed = 20261022; Tokens = 64; Concurrency = '1,4'; Extra = '["--spec-type","ngram-simple"]' }
    )
    foreach ($experimentTask in $experimentsTask) {
        $nameTask = $experimentTask.Name
        $argumentsTask = @(
            'tools/server/tests/bench-paired.py', 'run', '--baseline', $experimentTask.Baseline, '--candidate', $afterTask,
            '--model', $experimentTask.Model, '--output', "$OutputDirectory/$nameTask.json", '--plan', "$OutputDirectory/$nameTask-plan.json",
            '--stage', 'confirmation', '--pairs', $experimentTask.Pairs, '--seed', $experimentTask.Seed,
            '--tokens', $experimentTask.Tokens, '--concurrency', $experimentTask.Concurrency, '--threads', '8', '--threads-batch', '8',
            '--max-sample-gap', '5', '--candidate-args-json', $experimentTask.Extra
        )
        if ($experimentTask.Prompt) { $argumentsTask += @('--prompt', $experimentTask.Prompt) }
        Write-Output "Starting $nameTask"
        & $Python @argumentsTask *> "$OutputDirectory/$nameTask.log"
        if ($LASTEXITCODE -ne 0) { throw "Experiment failed: $nameTask. Raw results have been preserved." }
        Write-Output "Completed $nameTask"
    }
} finally {
    Pop-Location
}
