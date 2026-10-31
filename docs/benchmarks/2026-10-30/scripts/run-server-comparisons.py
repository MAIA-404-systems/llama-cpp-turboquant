"""Run fixed paired experiments sequentially after compilation and correctness checks."""
import argparse
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORK = ROOT / 'build-speed-oct29'
BASELINE = ROOT / 'build-speed-oct29/baseline-vulkan/llama-server.exe'
CANDIDATE = ROOT / 'build-normal/bin/Release/llama-server.exe'
MODELS = pathlib.Path(r'D:\github site etu\etu-ai\ai-server\models')
QWEN = MODELS / 'qwen2.5-1.5b-instruct-q4_k_m.gguf'
LLAMA = MODELS / 'Llama-3.2-1B-Instruct-Q4_K_M.gguf'
BENCH = ROOT / 'tools/server/tests/bench-paired.py'
EXPERIMENTS = {
    'cpu-default': (QWEN, '1,4', 0, 64, []),
    'cpu-penalties': (QWEN, '1,4', 0, 96, ['--repeat-penalty', '1.1', '--frequency-penalty', '0.2', '--presence-penalty', '0.3']),
    'vulkan-default': (QWEN, '1', 99, 64, ['--flash-attn', 'on']),
    'cpu-draft': (LLAMA, '1', 0, 64, ['--spec-type', 'draft-simple', '--spec-draft-model', str(LLAMA), '--spec-draft-n-max', '3', '--spec-draft-n-min', '0', '--spec-draft-p-min', '0', '--spec-draft-ngl', '0', '--spec-draft-threads', '8', '--spec-draft-threads-batch', '8', '--flash-attn', 'on']),
}

def command(name, prepare=False):
    runtime = name.startswith('threads-')
    pilot = name.endswith('pilot')
    model, concurrency, gpu, tokens, common = (QWEN, '1,4', 0, 64, []) if runtime else EXPERIMENTS[name]
    cmd = [sys.executable, str(BENCH), 'run', '--baseline', str(CANDIDATE if runtime else BASELINE), '--candidate', str(CANDIDATE), '--model', str(model), '--output', str(WORK / (name + '.json')), '--plan', str(WORK / (name + '.plan.json')), '--stage', 'pilot' if pilot else 'confirmation', '--pairs', '2' if pilot else '8', '--concurrency', concurrency, '--tokens', str(tokens), '--threads', '8', '--threads-batch', '8', '--slots', '4', '--context', '4096', '--gpu-layers', str(gpu), '--seed', '30102026', '--common-args-json', json.dumps(common)]
    if runtime:
        cmd += ['--candidate-args-json', json.dumps(['-tb', '2']), '--prompt-repeat', '4']
    if prepare:
        cmd[cmd.index('--output') + 1] = str(WORK / (name + '.prepared.json'))
        cmd += ['--prepare-only']
    return cmd

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('names', nargs='+', choices=list(EXPERIMENTS) + ['threads-pilot', 'threads-confirmation'])
    args = parser.parse_args()
    for name in args.names:
        if (WORK / (name + '.json')).exists():
            raise RuntimeError('Existing result must be preserved: ' + name)
    for name in args.names:
        with (WORK / (name + '.prepare.log')).open('wb') as log:
            subprocess.run(command(name, True), stdout=log, stderr=subprocess.STDOUT, check=True)
    for name in args.names:
        print('Starting ' + name, flush=True)
        with (WORK / (name + '.log')).open('wb') as log:
            result = subprocess.run(command(name), stdout=log, stderr=subprocess.STDOUT)
        print(f'Finished {name}: exit {result.returncode}', flush=True)
        if result.returncode:
            return result.returncode
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
