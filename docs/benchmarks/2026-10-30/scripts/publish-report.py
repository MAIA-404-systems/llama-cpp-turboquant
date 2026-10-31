"""Archive all evidence and render the speed report after every fixed experiment ends."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'build-speed-oct29'
ARCHIVE = ROOT / 'docs/benchmarks/2026-10-30'
REPORT = ARCHIVE / 'report'
NAMES = ['cpu-default', 'cpu-penalties', 'vulkan-default', 'cpu-draft']
LABELS = ['Qwen CPU - ordinaire', 'Qwen CPU - penalites actives', 'Qwen Intel Vulkan', 'Llama CPU - draft-simple']

def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def copy(source, directory):
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, directory / source.name)

def main():
    records = [read(WORK / (name + '.json')) for name in NAMES]
    if not read(WORK / 'check-draft-results.json')['pass'] or not read(WORK / 'penalties-confirmation/results.json')['completed']:
        raise RuntimeError('Draft checks or component measurements did not pass')
    if not all(record['completed'] for record in records):
        raise RuntimeError('Keep incomplete runs separate; do not publish a completed campaign')
    for name, record in zip(NAMES, records):
        if len(record['runs']) != 16 or not all(row['all_planned_pairs_present'] for row in record['summary']):
            raise RuntimeError('Missing planned pairs: ' + name)
    for name in NAMES + ['threads-pilot']:
        for suffix in ['.json', '.plan.json', '.log']:
            copy(WORK / (name + suffix), ARCHIVE / 'raw')
    for name in ['baseline-manifest.json', 'candidate-manifest.json', 'check-draft-results.json', 'pilot-cpu-threads.json']:
        copy(WORK / name, ARCHIVE / 'raw')
    for pattern in ['test-*.log', 'sampler-*.log', 'check-draft*.log', 'configure-final.log', 'build-final.log', 'build-tests-*.log', 'build-sampler-igpu.log', 'final-version.log', 'compile-harness.log']:
        for source in WORK.glob(pattern):
            copy(source, ARCHIVE / 'validation')
    for pattern in ['cpu-default.*.server.log', 'cpu-penalties.*.server.log', 'vulkan-default.*.server.log', 'cpu-draft.*.server.log', 'threads-pilot.*.server.log']:
        for source in WORK.glob(pattern):
            copy(source, ARCHIVE / 'validation')
    for name in ['bench-penalties.py', 'check-draft.py', 'run-server-comparisons.py', 'penalties-harness.cpp', 'compile-harness.cmd', 'publish-report.py']:
        copy(WORK / name, ARCHIVE / 'scripts')
    copy(WORK / 'protocol.md', ARCHIVE)
    copy(ROOT / 'tools/server/tests/bench-paired.py', ARCHIVE / 'scripts')
    copy(ROOT / 'tools/server/tests/plot-paired.py', ARCHIVE / 'scripts')
    for source in (WORK / 'penalties-confirmation').iterdir():
        if source.is_file():
            copy(source, ARCHIVE / 'penalties')
    (ARCHIVE / '.gitattributes').write_text('*.json -text whitespace=cr-at-eol\n*.py -text whitespace=cr-at-eol,-blank-at-eof\n*.cpp -text whitespace=cr-at-eol,-blank-at-eof\n*.cmd -text whitespace=cr-at-eol\n*.svg -whitespace\n*.log -text -whitespace\n', encoding='ascii')
    env = dict(os.environ, PYTHONPATH=str(ROOT / 'build-speed-evidence/plot-libs'), MPLCONFIGDIR=str(WORK / 'mpl-cache'))
    subprocess.run([sys.executable, str(ROOT / 'tools/server/tests/plot-paired.py'), *[str(WORK / (name + '.json')) for name in NAMES], '--output-dir', str(REPORT), '--labels', *LABELS, '--family-size', '8'], check=True, env=env)
    for ext in ['png', 'svg']:
        copy(WORK / 'penalties-confirmation' / ('penalties-comparison.' + ext), REPORT)
    micro_path = WORK / 'penalties-confirmation/results.json'
    micro = read(micro_path)
    micro_hash = hashlib.sha256(micro_path.read_bytes()).hexdigest()
    micro_target = REPORT / 'raw' / (micro_hash[:12] + '-penalties.json')
    shutil.copyfile(micro_path, micro_target)
    component = f'<section><h2>Calcul des penalites seul : ne pas confondre avec le debit du modele</h2><p>12 paires AB/BA, meme executable de test, anciennes et nouvelles DLL. Les petits lots sont egalement montres. Les gains de ce composant ne sont pas des gains de tokens/s du serveur.</p><img src="penalties-comparison.png" alt="Temps des penalites et rapports apparies sur douze cas"><p><a href="penalties-comparison.svg">Graphique vectoriel</a> | <a href="raw/{micro_target.name}">Mesures et empreintes completes</a></p></section>'
    html_path = REPORT / 'index.html'
    html = html_path.read_text(encoding='utf-8')
    html = html.replace('<h2>Reproduction et donnees sources</h2>', component + '<h2>Reproduction et donnees sources</h2>')
    html = html.replace('<h1>llama-server : comparaison appariee</h1>', '<h1>codex/speed : campagne des 30-31 octobre 2026</h1><p>Source A : 9968e9e93. Source B : 480b3400d. CPU et GPU Intel sur la meme machine. Le graphique ci-dessous distingue les cas ou un gain est etabli et ceux ou il ne l\'est pas.</p>')
    html = html.replace('<div class="intro">', '<div class="intro"><p><strong>Resultat : aucun gain global du serveur confirme dans les six scenarios. Les 48 comparaisons appariees ont des sorties identiques et stables. Le calcul des penalites seul est accelere, comme le montre le graphique de composant en bas de page.</strong></p>')
    html_path.write_text(html, encoding='utf-8')

    lines = ['# Vitesse du serveur - codex/speed', '', 'Campagne commencee le 29 octobre et terminee le 31 octobre 2026. Reference : `9968e9e93` ; optimisations : `480b3400d`. Le travail precedent est conserve. Aucun push.', '', '[Graphiques et mesures individuelles](benchmarks/2026-10-30/report/index.html) | [Protocole declare avant les mesures](benchmarks/2026-10-30/protocol.md). Demonstration locale : http://127.0.0.1:17777/speed/index.html.', '', '## Resultats du serveur complet', '', 'A et B sont les medianes du debit de bout en bout, prefill inclus et chargement/chauffe exclus. Le gain est la moyenne geometrique des rapports apparies B/A. IC bootstrap corrige entre cas du meme plan ; test des signes corrige sur une famille conservative de huit cas. Chaque ligne contient huit paires. Aucune mesure retiree.', '', '| Cas | Sessions | A tok/s | B tok/s | Gain [IC] | Victoires B | p corrige | Gain etabli |', '| --- | ---: | ---: | ---: | --- | ---: | ---: | --- |']
    for label, record in zip(LABELS, records):
        for row in record['summary']:
            metric = row['metrics']['tokens_per_second']
            gain = (metric['geometric_mean_ratio'] - 1) * 100
            lo, hi = [(v - 1) * 100 for v in metric['bootstrap_interval']]
            p = min(1, metric['sign_test']['one_sided_p_value'] * 8)
            supported = row['throughput_improvement_supported'] and p <= 0.05
            lines.append(f"| {label} | {row['concurrency']} | {row['versions']['baseline']['median_tokens_per_second']:.2f} | {row['versions']['candidate']['median_tokens_per_second']:.2f} | {gain:+.2f}% [{lo:+.2f}; {hi:+.2f}] | {metric['pairs_above_one']}/8 | {p:.5f} | {'Oui' if supported else 'Non'} |")
    lines += ['', 'Le seuil de gain pratique declare est +5%. Une ligne sans gain etabli ne prouve pas une acceleration, meme si son estimation centrale est positive. Le cas draft-simple utilise le meme Llama 1B comme cible et brouillon pour isoler le cout du rattrapage ; ce montage ne constitue pas une recommandation de deploiement.', '', '## Changements de code', '', '- Penalites CPU : table temporaire dense lorsque beaucoup de candidats sont presents, en conservant le compteur historique, les calculs et les fallbacks. Les logits sont testes bit a bit, y compris clone/reset, doublons et identifiants hors plage.', '- Sorties du sampler : evite les synchronisations et le reordonnancement lorsqu\'aucune sortie de sampling backend n\'existe. Les logits bruts et les sorties backend presentes restent synchronises. Le reordonnancement suit les buffers du dernier decode, meme apres detachement du sampler.', '- draft-simple : le rattrapage du brouillon met a jour son cache sans calculer de logits inutilises. Le prochain echantillonnage calcule ses propres logits.', '- Test GPU : le selecteur accepte les GPU integres, ce qui permet de tester effectivement Vulkan sur cette machine.', '', 'Aucun codec, format GGUF ou kernel de quantification modifie. Les nouvelles modifications concernent la vitesse ; la RAM n\'est pas un objectif de cette campagne.', '', '## Penalites isolees', '', 'Le microbenchmark utilise exactement le meme executable avec les DLL A/B, huit chauffes internes, 256 iterations, puis douze paires AB/BA. Les empreintes de toutes les bibliotheques de reference sont controlees avant et apres. La copie des candidats est incluse. Les checksums imprimes ne couvrent que le premier logit ; les tests C++ de correction couvrent les logits complets.', '', '| Vocabulaire | Historique | A us/apply | B us/apply | Rapport de vitesse | Paires favorables |', '| ---: | ---: | ---: | ---: | ---: | ---: |']
    for row in micro['summary']:
        if row['candidates'] == row['n_vocab']:
            lines.append(f"| {row['n_vocab']} | {row['history']} | {row['A_median_us']:.2f} | {row['B_median_us']:.2f} | x{row['geometric_mean_speed_ratio']:.2f} | {row['wins']}/12 |")
    lines += ['', 'Les lots de 40 candidats ne gagnent pas : environ 0,07-0,08 us avant contre 0,08-0,09 us apres. Les douze cas, y compris ces ralentissements observes, figurent sur le graphique. Le gain du composant ne doit pas etre presente comme une multiplication equivalente du debit du modele.', '', '## Reglages explores', '', 'Le pilote independant avec deux threads de prefill contre huit donne environ -2% a une session et -35% a quatre sessions. Sorties identiques, deux paires seulement : resultat exploratoire, configuration non retenue. Les huit threads sont conserves. Le premier essai llama-bench du 29 octobre precedait la fermeture des applications et reste exploratoire ; il ne participe a aucune confirmation.', '', '## Validation et couverture', '', '- Sept executables C++ passent : sampling, batch-alloc, server-queue, server-stream, server-task, turbo-quant et quantize-fns.', '- Six scenarios backend-sampler passent sur CPU et sur Intel Vulkan : absent, set_sampler, greedy, multi_sequence, mixed et cpu_mixed. Les logs Vulkan confirment 17/17 couches sur Vulkan0.', '- Brouillon : profondeurs 1/3/8, prefill en plusieurs batches, quatre sessions, cache reutilise et temperature positive avec graine fixe. Les 27 paires de reponses ont les memes tokens, texte et compteurs de draft. Des rejets de propositions sont effectivement observes.', '- Les 14 tests Python du protocole de comparaison passent.', '- Serveur CPU/Vulkan final recompile en Release MSVC 19.43, AVX2, OpenMP, CPU repack actif. Version annoncee : 10756 (480b3400d).', '- NVIDIA et AMD non testes faute de materiel local. Les tests sur modeles denses ne prouvent pas les permutations de sorties des modeles recurrents. Le test de brouillon ne couvre pas toutes les architectures ni le decalage de contexte.', '', '## Reproduction et fichiers', '', 'Serveur final : `build-normal/bin/Release/llama-server.exe`. Il faut conserver toutes les DLL adjacentes. Reference figee : `build-speed-oct29/baseline-vulkan/llama-server.exe`. Le comparateur local utilise desormais ces deux chemins ; son rapport des 19-20 octobre reste accessible.', '', 'Les plans JSON contiennent les arguments, hashes des modeles et executables/DLL, prompts tokenises, ordres et nombre de repetitions. Les scripts utilises sont archives sous `benchmarks/2026-10-30/scripts` ; les scripts de campagne sont executes depuis `build-speed-oct29` et doivent etre remis a cet emplacement pour reutiliser leurs chemins relatifs. `tools/server/tests/bench-paired.py` et `plot-paired.py` restent les outils generiques.', '', 'Machine : Intel Core Ultra 7 155U, 16 Go de RAM, GPU Intel integre. Applications lourdes fermees a la demande ; Codex reste ouvert. Un seul serveur mesure a la fois, sans compilation concurrente. Temperatures, frequences et charge externe ne sont pas verrouillees : les repetitions et les deux ordres reduisent ces biais sans les supprimer.', '']
    lines[4:4] = ['Les 48 comparaisons appariees ne confirment aucun gain global du serveur sur cette machine. Les sorties sont identiques et stables dans les six scenarios, sans interruption de l\'observation (ecart maximal de 0,12 s). Le calcul des penalites seul est accelere de x1,5 a x7,7 sur les vocabulaires complets, mais cela ne se traduit pas par une acceleration globale etablie. Cette branche ne doit donc pas etre annoncee comme un serveur nettement plus rapide sur la base de ces mesures.', '']
    lines += ['Les tests de correction ont ete executes sur les sources de travail avant le commit, puis le serveur a ete recompile pour embarquer `480b3400d`. Les sources de calcul sont identiques ; le hash du premier executable de regression differe donc du serveur final. Les comparaisons de performance et leurs controles de sorties utilisent le serveur final exact. La reference a ete capturee au snapshot source `9968e9e93`, mais annonce la version embarquee `e97764b89` ; les deux identites sont conservees dans le manifeste.', '']
    (ROOT / 'docs/speed-2026-10-30.md').write_text('\n'.join(lines), encoding='utf-8')
    print('Published', REPORT)
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
