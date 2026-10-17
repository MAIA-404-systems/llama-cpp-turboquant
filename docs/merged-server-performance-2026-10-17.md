# Serveur fusionne : modifications et mesures du 17 octobre 2026

La branche `codex/upgrades` contient maintenant `codex/concurrent-sessions`, les optimisations precedentes et deux corrections supplementaires. Fusion par avance rapide, sans suppression de branche ni push. Le serveur mesure est le commit `da16785dc`, version 10749, compile en Release statique MSVC 19.43. La reference est `32ce2e73c`, version 10744, avec le meme compilateur et le backend CPU.

Les gains demontres concernent surtout les sessions bloquees, les files de reponses chargees et les longs flux. Les essais Qwen ne demontrent pas une augmentation generale du debit : les chiffres positifs et negatifs sont conserves ci-dessous.

## Changements livres

| Commit | Changement | Effet attendu |
| --- | --- | --- |
| `0422a9151` | Allocation des batchs limitee aux sequences actives; filtrage min-p en place; retention des probabilites limitee aux reponses qui en ont besoin | Moins de parcours, allocations et donnees conservees |
| `a860f8ba2` | Files de reponses par identifiant et reveils cibles; tampon circulaire des flux reprenables; protection du cache des sessions actives | Moins de contention et de copies; pas de remplacement du KV d'une generation active |
| `0de386cd6` | L'echeance de reception commence avant l'acquisition du verrou | Le temps d'attente du verrou compte dans le delai |
| `6a8a71f45` | Selection d'une tache differee executable, en tenant compte du slot demande et des slots enfants | Une requete bloquee ne laisse plus une place libre inutilisee |
| `da16785dc` | Suppression de l'analyse de conversation dans les completions brutes et OpenAI completions | Evite de reparcourir et recopier tout le texte a chaque fragment |

L'ordonnanceur conserve la preference existante pour le slot libere et choisit sinon la premiere tache executable. Les identifiants de slots reboucles et les actions de sauvegarde/restauration/effacement utilisent l'etat reel du slot. Le remplissage se poursuit apres un lancement; une simple mise en attente ne rescane pas toute la file. Cela evite un cout quadratique lorsque beaucoup de clients ciblent une meme session occupee. Les requetes demandant plusieurs slots attendent toujours leur capacite complete; cette modification ne garantit pas une absence de famine pour tous les profils de charge.

Le raccourci d'analyse s'applique uniquement a `/completion` et `/v1/completions`. Les chemins chat, Responses, Anthropic et transcription conservent leur analyse, leurs outils et leurs messages de raisonnement. Le format des reponses brutes reste identique.

Les codecs TurboQuant et les kernels ne sont pas modifies. Ces changements de serveur sont communs aux backends, mais leurs gains sur GPU ne sont pas mesures ici.

## Validation

- Compilation de `llama-server` et des cinq suites ciblees reussie.
- CTest : `test-sampling`, `test-batch-alloc`, `test-server-queue`, `test-server-stream`, `test-server-task` : 5/5 passent.
- Test HTTP avec `stories260K.gguf` : 24/24 reponses mixtes streaming/non-streaming identiques a leur reference; 8/8 requetes intactes pendant quatre annulations; tous les slots redeviennent libres.
- Protection du cache : la generation active conserve son texte et ses 256 tokens pendant la soumission d'une requete sur son slot occupe.
- Nouveau test de file : deux sessions occupent les deux slots; une demande epinglee attend le premier; une demande generique attend derriere. La seconde session est annulee. La demande generique doit terminer pendant que la demande epinglee reste en attente.
- Relecture independante : verification des consommateurs du parseur, des moves, des slots enfants et des boucles de reprise. Le cout quadratique d'un rescan apres simple deferral a ete corrige avant livraison.
- Syntaxe Python/JavaScript et `git diff --check` verifies.

Le premier lancement du nouveau test natif de file a detecte une division par zero : l'horloge GGML n'etait pas initialisee dans le test sous Windows. L'ajout de `ggml_time_init()` dans le programme de test corrige cette initialisation; le serveur l'initialise deja. Le lancement final des cinq suites est vert.

### Effet concret de l'ordonnancement

| Scenario | Reference | Serveur fusionne |
| --- | --- | --- |
| Completion epinglee via un identifiant reboucle, puis requete generique | Toujours bloquee apres 2 000 ms, malgre un slot libre | Termine 15 ms apres liberation du slot |
| Effacement d'un slot occupe, puis requete generique | Toujours bloquee apres 2 000 ms, malgre un slot libre | Termine 31 ms apres liberation du slot |

Les 2 000 ms sont le seuil d'echec du test, pas la duree totale d'attente de la reference. Ces petits temps concernent le modele de test et demontrent la disparition d'un blocage; ils ne sont pas un debit extrapolable a un grand modele.

### Cout de l'analyse inutile des completions

Le meme microbenchmark est compile avec l'ancienne implementation de `server-task` puis la nouvelle, dans l'ordre avant/apres/apres/avant. Il ajoute 4 096 fragments de 32 octets, soit 128 Kio de sortie. Chaque execution mesure trois repetitions.

- Ancienne analyse : medianes de 685 a 898 microsecondes par fragment selon le format et le passage.
- Nouvelle branche courte : environ 0,002 microseconde, proche du plancher de ce test. Aucun facteur de multiplication du debit global n'est deduit de cette valeur.
- Texte retenu par les deux champs du parseur : 262 144 octets avant, zero apres. Cela ne represente pas toute la memoire de la requete.

Ce test isole `update()`, sans inference, JSON ni reseau. Les mesures ont ete faites pendant la phase de validation et ne constituent pas une mesure fine de quelques nanosecondes. Les anciens benchmarks des files et du tampon circulaire sont documentes dans [le rapport des sessions](concurrent-sessions-2026-10-17.md).

## Mesures de bout en bout sur Qwen

Machine : Intel Core Ultra 7 155U, 12 coeurs / 14 processeurs logiques, environ 16 Go de RAM, Windows. Modele : `qwen2.5-1.5b-instruct-q4_k_m.gguf`, 1 117 320 736 octets. Aucun serveur de benchmark lourd n'a ete execute en parallele avec cette comparaison. Les autres applications du poste sont restees ouvertes.

Configuration identique : CPU, 8 threads, 4 slots, contexte 8 192, batch/microbatch 512, caches K/V f16. Chaque requete genere 64 tokens, temperature zero, EOS ignore, reutilisation du prompt desactivee. Un lot de chauffe par niveau de concurrence est exclu. Deux passages par version, ordre ABBA. Le debit inclut prompt, attente, generation et livraison HTTP; le chargement du processus est exclu.

| Clients simultanes | Reference tokens/s | Fusion tokens/s | Ecart | TTFT median reference / fusion |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 20,68 | 19,64 | -5,0 % | 388 / 426 ms |
| 4 | 31,73 | 30,56 | -3,7 % | 1 200 / 1 179 ms |
| 8 | 32,76 | 34,28 | +4,7 % | 4 979 / 4 798 ms |

Il n'y a que deux lots mesures par version et par niveau. A quatre clients, la reference varie de 26,20 a 37,25 tokens/s, une amplitude bien superieure a l'ecart entre les medianes. La RAM est proche : environ 1 834 a 1 882 Mio de working set et 1 011 a 1 048 Mio de memoire privee suivant le lot. Aucun gain global de memoire n'est demontre dans ce scenario court.

Les textes sont identiques entre versions a un client. A quatre et huit clients, les empreintes ne sont pas toutes stables, y compris entre repetitions d'une meme version; le travail genere a toujours la meme longueur mais n'est pas textuellement identique. Le script conserve cette difference. Elle doit etre etudiee avec un batching controle avant toute conclusion de qualite ou de regression numerique. Les tests deterministes sur le petit modele restent distincts et passent.

Un balayage exploratoire de `llama-bench` sur la reference donne 16,77 / 21,36 / 24,10 tokens/s de generation a 2 / 4 / 8 threads. Il justifie le choix de 8 threads pour cette mesure locale, sans modifier le defaut du projet. Ce balayage n'utilise pas l'ordre ABBA et ne prouve pas un reglage optimal pour tous les modeles ou toutes les charges.

## Demonstration locale

Le comparateur existant reste accessible sur http://127.0.0.1:17777/. Il utilise le serveur de reference et `build-benchmark-new/bin/Release/llama-server.exe` pour la version fusionnee. Son code local, ignore par Git, a ete adapte pour afficher les vraies versions et empreintes des executables, enregistrer les commandes de lancement, conserver les mesures JSON, restaurer le dernier test et afficher les medianes de tous les lots. Les erreurs de flux et les nombres de tokens manquants ne sont plus traites comme des mesures valides. Les pourcentages sont masques si les sorties ne correspondent pas.

La demonstration via MAIA Beacon inclut le cout du proxy et utilise ses reglages. Elle est distincte de la mesure directe ci-dessus. Les fichiers dans `benchmark-comparison/results` contiennent les entrees, versions, commandes, empreintes des reponses et mesures brutes.

Demonstration executee : Qwen 1.5B, quatre requetes simultanees, contexte 4 096, plafond 128 tokens, deux repetitions ABBA. Debit median observe : 35,45 tokens/s pour la reference et 38,98 pour la fusion; TTFT median : 1,91 contre 1,96 s. La reference genere 428 puis 450 tokens par lot, la fusion 450 puis 450. Seul le second couple de lots a des sorties identiques (4/8 correspondances au total). Le comparateur affiche donc explicitement une comparaison non concluante et ne presente pas le rapport des debits comme un gain valide.

Les mesures et leur provenance sont conservees dans [les fichiers de ce rapport](benchmarks/2026-10-17/qwen-abba.json), [la demonstration Beacon](benchmarks/2026-10-17/beacon-demo.json), [le test avant](benchmarks/2026-10-17/deferred-before.json), [le test apres](benchmarks/2026-10-17/deferred-after.json) et [la validation HTTP](benchmarks/2026-10-17/concurrency.json). Les journaux complets des serveurs restent dans `build-benchmark-new`.

## Reproduire

```powershell
cmake --build build-benchmark-new --config Release --target llama-server test-server-queue test-server-stream test-server-task test-batch-alloc test-sampling --parallel 4
ctest --test-dir build-benchmark-new -C Release --output-on-failure -R '^(test-server-queue|test-server-stream|test-server-task|test-batch-alloc|test-sampling)$'
python tools/server/tests/check-concurrent-sessions.py build-benchmark-new/bin/Release/llama-server.exe build-benchmark-new/check-concurrent.json --model models/stories260K.gguf
python tools/server/tests/check-deferred-sessions.py build-benchmark-new/bin/Release/llama-server.exe build-benchmark-new/check-deferred.json --model models/stories260K.gguf
python tools/server/tests/bench-concurrent.py --baseline build-perf-audit/bin/Release/llama-server.exe --candidate build-benchmark-new/bin/Release/llama-server.exe --model 'D:\github site etu\etu-ai\ai-server\models\qwen2.5-1.5b-instruct-q4_k_m.gguf' --output build-benchmark-new/qwen-abba.json --concurrency 1,4,8 --repeats 2 --tokens 64 --threads 8
```

Le script Python utilise uniquement la bibliotheque standard, demarre ses propres processus et les arrete dans `finally`. Il enregistre les empreintes du modele et des executables ainsi que les arguments exacts. Les quantiles p95 sont descriptifs sur ce petit echantillon. Les identifiants de tokens SSE peuvent omettre les prefixes UTF-8 incomplets : le debit utilise le compte final du serveur, et l'egalite des sorties utilise ce compte et l'empreinte du texte complet.

Les essais NVIDIA, AMD et Intel GPU, la suite pytest complete et le sweep complet des backends ne sont pas executes. Les prochains gains globaux exigent de profiler le calcul du modele et de mesurer le batching, les longs contextes et les caches TurboQuant sur les GPU cibles. Le budget global des historiques et l'equite entre longs prompts restent des chantiers separes, non implementes ici.
