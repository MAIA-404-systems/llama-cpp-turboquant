# Mesures du serveur, branche codex/model-speed

Cette campagne distingue les modifications du code et les reglages du serveur. La reference des tests de code est la version fusionnee codex/upgrades, source 11d953afe. Les tests ngram comparent le meme executable final avec et sans cette option preexistante. Aucun resultat pilote ne participe aux confirmations.

Campagne commencee le 19 octobre et poursuivie le 20 octobre 2026. Sur le cas d'edition Qwen, ngram-simple apporte +30,0% de debit, IC 95% [+26,2%; +34,2%], avec 12/12 paires favorables et sorties identiques. La memoire privee maximale observee passe de 1011 a 1090 MiB. Les changements de code seuls ne montrent pas de gain sur les completions ordinaires Qwen. Le controle ngram sur prompts ordinaires est tres variable et ne confirme aucun gain, avec une ou quatre sessions.

La serie Phi a subi un timeout pendant une chauffe, apres trois paires completes. Les paires encore non mesurees ont ete reprises sous le meme plan, avec conservation de l'echec. Les statistiques Phi sont descriptives et exclues des revendications de confirmation. Voir [le journal de reprise](benchmarks/2026-10-19/recovery.md).

[Ouvrir les graphiques et toutes les mesures](benchmarks/2026-10-19/report/index.html). Le rapport est aussi expose dans le banc local : http://127.0.0.1:17777/performance.html.

## Resultats des series predeclarees

Debit de bout en bout : prefill et generation compris, hors chargement et chauffe. Les valeurs A et B sont des medianes. Le gain est la moyenne geometrique des rapports apparies B/A, et non le rapport de ces medianes.

| Experience | Sessions | Paires | A tok/s | B tok/s | Gain et intervalle bootstrap | Victoires B | p corrige, 7 cas | Gain etabli selon le protocole |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- |
| Qwen 1.5B - code serveur | 1 | 12 | 21.85 | 21.68 | -0.18% [-3.53; +3.10]%, IC 97.5% | 6/12 | 1.00000 | Non |
| Qwen 1.5B - code serveur | 4 | 12 | 37.63 | 38.25 | -0.57% [-10.41; +5.88]%, IC 97.5% | 8/12 | 1.00000 | Non |
| Qwen 1.5B - edition, ngram | 1 | 12 | 15.71 | 20.11 | +30.05% [+26.22; +34.24]%, IC 95% | 12/12 | 0.00171 | Oui |
| Phi 3.5 Mini - code serveur | 1 | 8 | 8.83 | 8.63 | -2.64% [-11.12; +6.59]%, IC 97.5% | 3/8 | 1.00000 | Non |
| Phi 3.5 Mini - code serveur | 4 | 8 | 13.50 | 13.58 | +2.04% [-3.01; +7.94]%, IC 97.5% | 4/8 | 1.00000 | Non |
| Qwen 1.5B - ordinaire, ngram | 1 | 8 | 21.11 | 22.10 | +12.66% [-9.49; +55.08]%, IC 97.5% | 4/8 | 1.00000 | Non |
| Qwen 1.5B - ordinaire, ngram | 4 | 8 | 37.36 | 37.35 | -6.35% [-35.35; +33.10]%, IC 97.5% | 3/8 | 1.00000 | Non |

Les intervalles du graphique sont corriges entre les cas du meme plan (95% ou 97,5%). La colonne p applique en plus une correction de Bonferroni aux sept cas declares. Les deux ordres A/B doivent etre favorables, les sorties identiques et stables, les longueurs valides et toutes les paires completes. Le seuil utile predeclare est +5% ; une petite difference statistique ne suffit pas a revendiquer un gain important.

## Latence, memoire et controle du travail

| Experience / sessions | Premier token median A / B, ms | Pic memoire privee A / B, MiB | RAM disponible minimale, MiB | Sorties egales et stables | Plus long trou observateur, s |
| --- | ---: | ---: | ---: | --- | ---: |
| Qwen 1.5B - code serveur, 1 | 322 / 338 | 1026 / 1026 | 1865 | Oui | 0.115 |
| Qwen 1.5B - code serveur, 4 | 1060 / 979 | 1026 / 1026 | 1856 | Oui | 0.127 |
| Qwen 1.5B - edition, ngram, 1 | 4746 / 4536 | 1011 / 1090 | 1947 | Oui | 0.164 |
| Phi 3.5 Mini - code serveur, 1 | 1216 / 1212 | 4606 / 4605 | 105 | Oui | 0.128 |
| Phi 3.5 Mini - code serveur, 4 | 4217 / 4043 | 4605 / 4605 | 1 | Oui | 0.157 |
| Qwen 1.5B - ordinaire, ngram, 1 | 347 / 339 | 1027 / 1079 | 4700 | Oui | 0.116 |
| Qwen 1.5B - ordinaire, ngram, 4 | 1027 / 1042 | 1025 / 1078 | 1 | Oui | 4.296 |

Les pics memoire sont echantillonnes toutes les 100 ms pendant les requetes ; ils excluent le chargement et la chauffe. Ce sont des mesures descriptives, pas une preuve de reduction de memoire. Les requetes utilisent /completion et des tokens pretokenises, sans template de conversation ; ce protocole ne mesure pas tous les usages de chat ou les arrivees aleatoires en production.

La RAM disponible descend jusqu'a environ 1 MiB pendant certaines mesures Phi et du controle ngram a quatre sessions. Cette pression memoire et la forte variabilite limitent fortement leur interpretation. Aucun point n'a ete retire. La serie d'edition conserve au minimum 1947 MiB disponibles ; elle ne presente pas ces episodes de saturation.

## Modifications conservees

- Les optimisations anterieures de codex/upgrades et concurrent-sessions restent presentes : traitement des sequences actives, files de reponses par requete, reveils cibles, tampon circulaire de streaming, protection des sessions occupees, delais de verrouillage et lancement des requetes executables derriere une requete bloquee. Le parsing de conversation inutile pour les completions brutes avait deja ete retire.
- `afd4f10d3` : reutilisation des pools CPU du serveur et partage du pool lorsque les parametres generation/batch correspondent. Les contextes sont detruits avant les pools ; le reveil les recree. Les contextes multimodaux et les modeles de brouillon separes sont exclus pour eviter une contention. Sous OpenMP, les workers etaient deja reutilises par le runtime : ne pas attribuer automatiquement un gros gain a ce changement.
- `632402edc` : copie du sampler seulement lorsqu'une restauration speculative est possible. Les contextes FULL conservent toujours leur sauvegarde ; les contextes RS la conservent si le rollback maximal peut depasser leur capacite. Les Transformers ordinaires evitent ainsi une copie d'etat et ses allocations a chaque verification. Aucun changement du calcul des probabilites ou du choix des tokens.
- Comparateur reproductible : plans figes, ordres AB/BA equilibres aleatoires, warmups exclus, empreintes du modele/des executables/DLL/sorties, conservation des erreurs et mesures negatives, detection des interruptions, tests statistiques et graphiques PNG/SVG/HTML.
- Aucun codec, kernel ou format de quantification modifie. `ngram-simple` existait deja : son effet est attribue au reglage, pas a une nouvelle invention de cette branche.

## Validation et limites

- Serveur final CPU recompile en Release MSVC, AVX2, OpenMP, huit threads pour les mesures. Sept tests C++ passent : sampling, batch-alloc, server-queue, server-stream, server-task, quantize-fns, turbo-quant.
- Quatorze tests du comparateur et du rendu passent, dont le rejet d'une confirmation avec pauses de l'observateur, sorties differentes, paires manquantes, reprise interrompue ou correction statistique globale insuffisante.
- Test HTTP de concurrence : 24/24 reponses identiques a leurs references, maintien des requetes actives et differees, annulation de clients et liberation des slots.
- Cache q8_0/turbo3 et flash attention : 20 completions mesurees sur Qwen, une et quatre sessions, sorties identiques entre ancien et nouveau serveur. Serveur Vulkan final : 20 completions CPU/GPU valides, sorties stables par backend mais differentes entre CPU et GPU. Ces tests courts ne prouvent aucun gain de vitesse ni equivalence numerique des backends.
- Tests de file differee passes, y compris operations sur les slots. Veille/reveil : deux cycles pour chacun des pools partages et separes, trois initialisations et huit reponses identiques par configuration. La terminaison forcee du processus ne prouve pas un arret gracieux.
- Les comparaisons controlent les sorties produites sur deux GGUF reels ; la serie Phi reprise ne confirme aucun gain. Les chemins de restauration FULL/RS restent revus par invariant mais ne sont pas executes avec un modele recurrent local.
- Machine : Core Ultra 7 155U, 12 coeurs / 14 threads logiques, 16 Go de RAM. Codex reste ouvert. La pression memoire est enregistree ; temperature et frequence ne sont pas verrouillees. Les intervalles ne suppriment pas tous les facteurs externes.
- Les GPU NVIDIA et AMD sont absents : aucun gain etabli sur ces plateformes. Le build Vulkan Intel et ses pilotes exploratoires ne prouvent pas un gain general ; certaines sorties CPU/GPU different, ce qui interdit ici une revendication a sorties strictement identiques.

## Pistes explorees sans promesse de gain

VNNI, suppression d'OpenMP, six threads, affinite sur les coeurs performants/mixes et offload Vulkan ont ete explores. Leurs pilotes sont conserves separement ; les gains instables ou regressions ne sont pas presentes comme des ameliorations. Le pilote pinned6 contient deux interruptions communes au serveur et a l'observateur de plus de 400 et 1300 secondes : son apparent gain de +1826% est contamine et exclu de toute conclusion. Aucun echantillon de confirmation n'est retire pour ameliorer le resultat.

## Executables et reproduction

Le serveur CPU mesure est `build-benchmark-new/bin/Release/llama-server.exe`. Sa version affiche `10753 (e3f79a282)` ; les commits suivants ne modifient que le protocole et les documents. Son SHA256 est `0990d86f310cbe9ad19d1343a6636529fbc8586a60aaae68a09b13fde497aedb`. La reference est conservee dans `build-speed-evidence/baseline/llama-server.exe`, SHA256 `cba41d4d3f3dcd94b7b8d478519f81dacccc8e9c82519b7b7f4d3b8238bb24ba`.

Le serveur final avec Vulkan est `build-normal/bin/Release/llama-server.exe`. Conserver toutes les DLL voisines lors d'une copie. Voir les [options de compilation](benchmarks/2026-10-19/builds.md) et le [manifeste des executables et DLL](benchmarks/2026-10-19/validation/final-builds.json). Ce build distinct ne remplace pas le binaire CPU mesure.

Pour le profil d'edition seulement, utiliser le serveur avec `-t 8 -tb 8 -np 4 -c 8192 -ngl 0 --spec-type ngram-simple` et le modele habituel. Ce reglage doit etre revalide sur les autres modeles et types de requetes ; ne pas l'activer globalement sur la seule foi du test d'edition.

Le test d'edition mesure les 256 premiers tokens produits apres un prompt de 398 tokens. Il compare la vitesse et l'identite des sorties, pas la reussite fonctionnelle d'une reecriture complete du module. Chaque requete speculative mesuree accepte 189 des 286 tokens proposes ; ces tokens acceptes remplacent une partie des passages autoregressifs.

Le [protocole](benchmarks/2026-10-19/protocol.md), le [script PowerShell](benchmarks/2026-10-19/run-confirmation.ps1) et le [prompt d'edition](benchmarks/2026-10-19/editing-prompt.txt) sont archives. Pour reproduire, executer le script avec `-Python <python.exe> -ModelDirectory <dossier GGUF> -OutputDirectory <nouveau dossier>`. Le comparateur refuse d'ecraser les resultats. Les plans complets sont inclus dans chaque JSON du rapport. Les binaires et modeles locaux ne sont pas ajoutes au depot.

Les rapports generes se reproduisent avec `tools/server/tests/plot-paired.py <les quatre fichiers JSON> --output-dir <dossier>` ; matplotlib est necessaire seulement au rendu des graphiques. Le banc local 17777 expose les graphiques ; sa page interactive historique peut utiliser une reference plus ancienne, dont elle affiche la provenance.

Le [rapport de la fusion precedente](merged-server-performance-2026-10-17.md) detaille les gains de files d'attente et de sessions bloquees. Ces mesures ne sont pas melangees aux nouveaux essais de debit des modeles.

Tous les commits sont locaux. Aucun push effectue.
