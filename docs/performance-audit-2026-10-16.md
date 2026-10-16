# Audit vitesse et memoire du fork TurboQuant

Date : 2026-10-16. Base : `32ce2e73c`, branche locale `codex/upgrades`.

## Portee et methode

Priorite : vitesse de generation, puis debit de traitement des prompts et consommation memoire. L'audit couvre le moteur commun, le serveur, le sampling et les chemins TurboQuant de CPU, CUDA/HIP, Vulkan, Metal et SYCL. Il s'agit d'une inspection ciblee des chemins critiques, pas d'une preuve exhaustive sur toutes les architectures et tous les modeles du depot.

Les modifications livrees sont dans le code commun. Les modifications de kernels restent des propositions, car les gates du depot exigent notamment des tests numeriques CUDA qui ne sont pas disponibles sur cette machine. Aucun changement du codec `ggml/src/ggml-turbo-quant.c`, des formats GGUF ou des constantes de quantification.

Machine de validation : Windows x64, Intel Core Ultra 7 155U, MSVC 19.43, build Release statique avec AVX2/FMA/F16C. Les outils NVIDIA/CUDA ne sont pas accessibles. Le SDK Vulkan est installe, mais cela ne constitue pas une validation sur GPU Intel, AMD ou NVIDIA.

## Modifications retenues

1. `src/llama-batch.cpp` : eviter le parcours de la matrice de couplage quand aucune sequence n'est couplee; limiter la validation aux sequences presentes; ne remettre a zero cette matrice que si elle a ete utilisee. Avec le cache unifie, `n_seq_max` peut valoir 256 : le code effectuait auparavant jusqu'a 65 536 tests de bits par appel. Les controles de coherence des positions restent actifs.
2. `src/llama-sampler.cpp` : filtrage min-p en place, dans l'ordre initial, apres verification qu'il reste assez de candidats. Le fallback trie encore le tableau original si `min_keep` ne peut pas etre satisfait. Suppression du vecteur temporaire et de sa recopie. Le chemin deja trie ne change pas; une chaine utilisant top-k avant min-p peut donc ne tirer aucun gain de cette modification.
3. `tools/server/server-context.cpp` : conserver l'historique des probabilites uniquement pour les reponses non streamees qui le demandent. Les chunks streames transportent deja leurs propres probabilites. Transfert de l'historique final par deplacement, apres retrait des tokens d'arret, au lieu d'une copie profonde.
4. `tools/server/server-queue.cpp` : utiliser la recherche de l'`unordered_set` des requetes en attente au lieu de parcourir toutes les requetes pour chaque resultat. Cout moyen constant, au lieu d'un parcours lineaire, sous le meme verrou.

Les changements ne forcent ni une quantification plus agressive, ni un changement de sampler, ni une reduction du contexte. Ils peuvent beneficier aux applications utilisant les backends NVIDIA, AMD, Intel ou CPU, mais leur gain depend de la part du temps passee dans ces fonctions.

## Mesures et validation

Les executables d'origine ont ete conserves dans `build-perf-audit/baseline/`, ceux modifies sont dans `build-perf-audit/bin/Release/`. Les nouveaux tests et microbenchmarks ont ete compiles avec les deux versions. Mesures dans l'ordre origine, modifiee, modifiee, origine, sans compilation ni autre test lance par l'agent en parallele.

Les microbenchmarks ne doivent pas etre presentes comme une acceleration equivalente de toute l'inference. Le petit modele stories260K est un GGUF F32 de 292 800 parametres et 1 185 376 octets; il sert a la non-regression et a exposer les frais fixes. Il ne represente pas un modele de production de plusieurs milliards de parametres.

### Temps des fonctions isolees

Les intervalles indiquent les deux valeurs observees dans les deux passages de chaque executable, pas des intervalles de confiance. Pour les batches : mediane de cinq repetitions de 10 000 appels apres 100 appels de chauffe. Pour min-p : moyenne de 256 appels apres chauffe, y compris la remise en place des candidats dans le benchmark existant.

| Operation | Origine, us/appel | Modifie, us/appel |
|---|---:|---:|
| Batch, 1 token, sans couplage, limite 256 sequences | 56.780 - 91.012 | 0.936 - 0.938 |
| Batch, 8 tokens, sans couplage, limite 256 sequences | 54.115 - 106.968 | 1.833 - 1.882 |
| Batch, 1 token, 2 sequences couplees | 58.974 - 104.910 | 1.686 - 1.778 |
| Batch, 8 tokens, 2 sequences couplees | 60.254 - 121.155 | 3.108 - 3.214 |
| Min-p, vocabulaire 32 768, logits entre -2 et 0 | 469.090 - 629.844 | 130.602 - 139.703 |
| Min-p, vocabulaire 32 768, logits entre -20 et 0 | 118.832 - 157.141 | 102.160 - 102.484 |
| Min-p, vocabulaire 131 072, logits entre -2 et 0 | 2318.027 - 2886.211 | 595.656 - 660.602 |
| Min-p, vocabulaire 131 072, logits entre -20 et 0 | 532.742 - 712.867 | 479.504 - 483.445 |

Pour min-p, `p=0.2`, `min_keep=1` et ordre des candidats non trie. Les logits sont generes par une suite deterministe. Le cas entre -2 et 0 conserve beaucoup plus de candidats et beneficie davantage de la suppression des allocations/recopies. Aucun buffer scratch n'est ajoute dans le sampler.

### Inference complete : pas de gain global etabli

La variabilite du poste est trop grande pour annoncer un pourcentage fiable en tokens/s. Avec `llama-bench`, F16/F16, FA, 128 tokens de prompt, 64 de generation et cinq repetitions, le decode a un thread varie de 4345 a 6242 tokens/s pour l'origine, et de 5272 a 5620 pour la version modifiee. Ce benchmark utilise le cache non unifie et n'expose donc pas le parcours de 256 x 256 du cas principal.

Un second essai serveur force le cache unifie, un seul slot, un thread et l'affinite sur le CPU logique 0. Apres une requete de chauffe, huit requetes generent chacune 512 tokens. Les medianes successives sont 840 (origine), 1104 (modifie), 901 (modifie), 1099 (origine) tokens/s. La dispersion et le recouvrement empechent egalement une conclusion globale. Le texte genere a le meme SHA-256 pour les 36 requetes. Ces resultats sont conserves dans `build-perf-audit/server-perf.json`.

### Non-regression

- Compilation Release reussie pour la bibliotheque, le serveur, llama-bench et les tests concernes.
- `test-batch-alloc` : 32 tests, 212 assertions, aucun echec. Les nouveaux cas couvrent les IDs de sequence eleves, les sequences divergees, la reutilisation apres echec, la reservation et les changements de limite de sequences.
- `test-sampling` : reussi, y compris ordre et contenu des candidats, `min_keep=0`, fallback insuffisant, `min_keep` superieur au vocabulaire, tableau vide et reutilisation du sampler.
- `test-turbo-quant` et `test-quantize-fns` : reussis avant et apres. Les caches turbo sont normalement ignores par `test-quantize-fns`; ils sont verifies par le test codec separe.
- CTest : 4/4 suites reussies, 8.41 secondes pour la passe enregistree. `build-perf-audit/ctest-candidate.log` contient le resultat.
- HTTP local : 18 requetes par version, dont streaming/non-streaming, temperatures 0 et 0.8, `top_k=0`, `min_p=0.2`, probabilites demandees ou non, mots d'arret et huit requetes avec quatre clients concurrents. Textes et probabilites sequentielles normalises identiques avant/apres. Pour les requetes concurrentes, comparaison du texte et verification du nombre de probabilites; leur valeur flottante peut varier avec le batching, deja sur l'origine.
- Les deux fichiers normalises `server-baseline.json` et `server-candidate.json` ont le SHA-256 `d65022ad6086b3246efeb77c86aca32a2bbe31ca7e5661c64ef0dd5c065f9d3c`.
- Ajout d'un test pytest de concordance streaming/non-streaming dans `tools/server/tests/unit/test_completion.py`. Syntaxe verifiee; suite pytest complete non executee (dependances absentes). La validation HTTP ci-dessus est executee par un harness local utilisant la bibliotheque standard Python.
- Smoke CPU `llama-bench` avec K=f16 et V=turbo2/turbo3/turbo4 : six cas prefill/decode executes avec succes. Un premier essai K=q8_0 a ete rejete de facon identique avant/apres : ce petit modele a une dimension de tete K de 8, incompatible avec le bloc q8_0 de 32. Les essais valides utilisent donc K=f16.
- `git diff --check` : reussi. Aucun fichier sous `ggml/` modifie. Le SHA-256 du codec est `bb43749085106fd1ac504ba3bcfbec4a399405ca4148b253a7dc5eec8c927bb7`.

Limites : pas de sweep `test-backend-ops` CPU + CUDA0, pas de test numerique GPU, pas de mesure VRAM ni de perplexite sur un modele de production. Le smoke llama-bench verifie l'execution, pas la qualite. Aucun gain GPU ou reduction globale de RAM/VRAM n'est revendique pour les changements livres. La reduction memoire du serveur concerne l'historique de probabilites evite et la copie finale supprimee.

### Reproduction

```powershell
cmake -S . -B build-perf-audit -G "Visual Studio 17 2022" -A x64 -DBUILD_SHARED_LIBS=OFF -DLLAMA_BUILD_TESTS=ON -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_APP=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_OPENSSL=OFF -DGGML_NATIVE=ON
cmake --build build-perf-audit --config Release --target test-batch-alloc test-sampling test-turbo-quant test-quantize-fns llama-server llama-bench --parallel 4 -- /nr:false
ctest --test-dir build-perf-audit -C Release --output-on-failure -R "^(test-batch-alloc|test-sampling|test-turbo-quant|test-quantize-fns)$"
build-perf-audit/bin/Release/test-batch-alloc.exe --bench 10000
build-perf-audit/bin/Release/test-sampling.exe --bench-min-p
build-perf-audit/bin/Release/llama-bench.exe -m models/stories260K.gguf -p 128 -n 64 -t 1,4 -ngl 0 -fa on -ctk f16 -ctv f16 -r 5 -o json
build-perf-audit/bin/Release/llama-bench.exe -m models/stories260K.gguf -p 16 -n 8 -t 1 -ngl 0 -fa on -ctk f16 -ctv turbo2,turbo3,turbo4 -r 1 -o json
```

Le modele utilise provient de [ggml-org/models, stories260K.gguf](https://huggingface.co/ggml-org/models/resolve/main/tinyllamas/stories260K.gguf), SHA-256 `270cba1bd5109f42d03350f60406024560464db173c0e387d91f0426d3bd256d`. Il est conserve localement sous `models/`, ignore par Git. Les scripts de comparaison HTTP, leurs logs, les JSON et les executables sont conserves dans le dossier de build ignore par Git. Les options des commandes ci-dessus servent a ce build de validation; elles ne sont pas une prescription pour les binaires de production. En particulier, OpenSSL et les backends GPU sont desactives dans ce build CPU.

MSBuild et Ninja se bloquaient dans le bac a sable sur les services MSVC/PDB; la compilation a reussi hors du bac a sable, apres approbation automatique. Les connexions HTTP locales ont egalement necessite cette execution hors du bac a sable. Aucune installation systeme n'a ete modifiee.

## Travaux prioritaires encore a realiser

Les priorites ci-dessous sont fondees sur le code et les couts evites. Aucun pourcentage de gain GPU n'a ete mesure ici.

| Priorite | Cible | Constat et optimisation proposee | Validation requise |
|---|---|---|---|
| P1 | CUDA Flash Attention | La taille du buffer de sortie reserve un espace K/V f16 supplementaire pour TILE/MMA, alors que les conversions allouent maintenant leurs propres buffers. Unifier les allocations et supprimer la reservation devenue inutilisee. | Memoire de graphe, capture/rejeu, FA numerique, MLA et K/V asymetriques, CUDA + HIP |
| P1 | CUDA TQ dense en decode | Reutiliser la pre-rotation q8_1 des activations entre projections partageant `src1`; le helper de cache existe deja pour MoE. | TQ3/TQ4, graphes actives/desactives, vues stridiees, changements d'adresses et de tailles |
| P1 | Vulkan TQ dense en prefill | Le dispatch matrice-matrice n'inclut pas TQ3/TQ4 et dequantifie entierement les poids en f16. Adapter le chemin a activations prerotees deja present pour MoE. | MUL_MAT/MUL_MAT_ID, petits et grands batchs, formes non alignees, AMD/Intel/NVIDIA |
| P1 | CPU poids TQ | Les produits scalaires dequantifient les deux operandes en f32 puis accumulent scalairement. Ajouter progressivement SIMD, puis reutiliser les activations tournees entre lignes. | AVX2/AVX512/NEON, reference numerique et perplexite; arrondis a surveiller |
| P1 | HIP attention turbo, dimension 256 | Examiner la pression sur les registres et les debordements vers scratch, plutot que seulement le volume de cache compresse. Revoir le tiling et la quantite de valeurs vivantes. | Metriques du compilateur et mesures AMD reelles, dimensions 128/256, K/V asymetriques |
| P2 | CUDA synchronisations | Evaluer le suivi des streams ayant reellement du travail pour eviter les synchronisations redondantes, en particulier sur Windows. | Toutes les soumissions du fork, copie/event/graphes, une puis plusieurs cartes; ne pas extrapoler les mesures d'autres auteurs |
| P2 | Preparation KV cote CPU | Pour un seul microbatch, rechercher le slot sans copier, appliquer temporairement puis restaurer les metadonnees. | Cache plein, echec de preparation, sequences partagees, SWA, sauvegarde/restauration et logits identiques |
| P2 | Masques d'attention cote CPU | Quand `n_tps == 1`, ne pas construire les tables de reutilisation du masque, puisqu'aucune ligne suivante du stream ne peut en profiter. | Masques f16/f32 identiques, causal/non-causal, SWA, M-RoPE et Alibi |
| P2 | Vulkan TQ matvec | Eviter de refaire la WHT des activations dans chaque tuile de sorties; reutiliser une pre-rotation ou ajouter un chemin subgroup avec fallback portable. | Wave32/wave64, anciens GPU, vues stridiees et numerique |
| P2 | Vulkan MoE | Fusionner la copie stridee et la rotation des activations en un shader, au lieu de copie + barriere + WHT. | f16/f32, non-contigu, cache de pre-rotation et synchronisation |
| P2 | Metal TQ | Retablir un matvec correct pour petits batchs et remplacer la rotation/restauration en place de l'entree par un scratch partage. | Cas Gemma4 ayant motive le contournement, dense/MoE, concurrence et hazards |
| P2 | Intel SYCL | Verifier d'abord le support reel des poids TQ : aucun TQ3_1S/TQ4_1S trouve dans le backend inspecte, malgre la declaration dans AGENTS. Corriger le dispatch avant de promettre un kernel natif. | Support annonce vs executions reelles, absence d'abort, fallback CPU, tests numeriques Intel |
| P3 | SYCL WHT | Remplacer les echanges repetes en memoire locale par des permutations de sous-groupe lorsque possible. | Dimensions et tailles de sous-groupes, justesse puis temps total |
| P3 | Sampling typical | Reutiliser les trois vecteurs temporaires entre appels si le profil montre un cout significatif. | Taille retenue par sampler, clone/reset, plusieurs slots, sorties identiques |

### Elements de code pour reprendre les travaux GPU

- CUDA : `ggml/src/ggml-cuda/fattn.cu`, `ggml_cuda_flash_attn_ext_get_alloc_size`; `fattn-common.cuh`, allocations `K_f16`/`V_f16` dans `launch_fattn`. Le dimensionnement supplementaire vient de `f8f0a47a55`; le retour aux allocations separees est visible dans `5fd3089472`. Pour des K et V distincts, dimension 128, 8 tetes KV et 32 768 positions, la reservation f16 supplementaire represente 128 MiB par sortie vivante concernee. Ce calcul n'est pas une mesure du pic VRAM : l'allocateur peut reutiliser la memoire entre noeuds.
- CUDA : `ggml/src/ggml-cuda/mmvq-tq.cu`, `tq_prerotate_q8_1_cached` est utilise pour MoE; le chemin dense alloue et lance encore directement sa pre-rotation. Le prefill natif NVIDIA dequantifie encore les poids en f16 avant cuBLAS pour les grands batchs; un kernel TQ matrice-matrice est un chantier plus important.
- Vulkan : `ggml_vk_get_mul_mat_mat_pipeline`, `qx_needs_dequant`, `prealloc_x` et le chemin de pre-rotation de `MUL_MAT_ID` dans `ggml/src/ggml-vulkan/ggml-vulkan.cpp`. Une matrice 4096 x 4096 exige 32 MiB pour sa seule expansion f16.
- CPU : `ggml_vec_dot_tq_q8_0_impl` et les TODO SIMD des fonctions TQ dans `ggml/src/ggml-cpu/ggml-cpu.c`. Les buffers f32 actuels sont sur la pile; ne pas les decrire comme des allocations heap.
- Metal : `ggml/src/ggml-metal/ggml-metal-ops.cpp`, choix force de `mul_mm` pour TQ, rotation/restauration de `src1`, resets de concurrence. Ne pas retirer les barrieres sans supprimer la mutation de l'entree.
- Vulkan matvec : `ggml/src/ggml-vulkan/vulkan-shaders/mul_mat_vec_tq4_1s.comp`, cinq etapes WHT en memoire partagee et sept barrieres par bloc. Conserver une solution wave64 correcte.
- Intel : `ggml/src/ggml-sycl/turbo-wht.cpp`, `ggml-sycl.cpp` et `convert.cpp`. Distinguer le support des caches turbo du support des poids TQ.

## Reglages a mesurer sur les machines cibles

- Mesurer separement le prefill, le decode a contexte court et long, le temps avant le premier token, et le debit agrege a plusieurs requetes. Un bon score de prefill ne garantit pas une generation rapide.
- Comparer `f16/f16`, `q8_0/q8_0`, `q8_0/turbo3`, `turbo3/turbo3` et `turbo4/turbo4` avec Flash Attention. La compression du cache peut economiser la memoire mais ajouter du calcul; elle n'est pas toujours la configuration la plus rapide quand tout tient deja en VRAM. MLA exige des types K/V identiques.
- Pour les poids TQ, comparer `GGML_TQ_NATIVE=1` au mode de conversion actuel. Le decode et le prefill ont des compromis differents; ne pas activer ce mode globalement sans mesurer les deux.
- Tester `-t` et `-tb` separement sur CPU hybride. Davantage de threads peut augmenter les synchronisations ou saturer la bande passante. Mesurer 1/2/4/8 threads, puis les configurations disponibles, au lieu d'imposer tous les threads logiques.
- Comparer Release et LTO, avec ISA adaptee a la cible. Pour les binaires distribues, conserver les variantes CPU et la detection existantes; ne pas imposer les instructions du poste de compilation a tous les utilisateurs.
- Ajuster batch/microbatch, nombre de slots, longueur de contexte et offload selon la VRAM. Eviter de consommer toute la VRAM en cache si cela oblige a garder davantage de couches sur CPU.
- Evaluer le decodage speculatif deja present seulement avec un draft compatible et un taux d'acceptation suffisant. Mesurer le cout du draft et sa memoire en plus du modele cible.
- Comparer Vulkan et SYCL sur Intel, CUDA et Vulkan sur NVIDIA, HIP et Vulkan sur AMD avec exactement les memes modeles et prompts. Ces choix dependent des kernels disponibles, du pilote et de la taille des batchs.

## Recherche des travaux existants

- [min-p en place, PR upstream #23079](https://github.com/ggml-org/llama.cpp/pull/23079) : besoin deja identifie. La presente approche conserve l'ordre des candidats et le tableau original lorsque le fallback est necessaire.
- [Synchronisations CUDA, PR upstream #29796](https://github.com/ggml-org/llama.cpp/pull/29796) : piste existante a evaluer, pas un gain reproduit ici. Au moment de l'audit, proposition Draft limitee a CUDA natif et un device logique.
- [Ralentissement turbo4 a long contexte, fork #102](https://github.com/TheTom/llama-cpp-turboquant/issues/102) : motivation pour comparer vitesse et compression separement.
- [Pression registres HIP, fork #294](https://github.com/TheTom/llama-cpp-turboquant/issues/294) : mesures rapportees par le projet, non reproduites sur ce poste.
- [Vulkan a long contexte, fork #180](https://github.com/TheTom/llama-cpp-turboquant/issues/180) : rapport utilisateur et hypotheses a profiler; ne pas prendre toutes les causes proposees pour des conclusions etablies.

## Validation a exiger pour les futurs kernels

Respecter `AGENTS.md` : `test-turbo-quant`, `test-quantize-fns`, sweep `test-backend-ops` CPU + CUDA0, et `llama-bench` avec caches turbo avant de modifier la quantification ou les backends. Ajouter les tests propres au backend touche. Verifier le nombre de cas effectivement executes et les lignes `not supported`; `0/0` ne constitue pas une validation.

Pour TQ : MUL_MAT et MUL_MAT_ID aux batchs 1/2/4/8/16/128/512, TQ3/TQ4, vues stridiees et dimensions non multiples des tuiles. Pour les caches : TURBO_WHT, tests dedies SET_ROWS_TURBO3/SET_ROWS_TURBO4, attention aux dimensions 128/256 et K/V asymetriques. Mesurer egalement la qualite sur un vrai corpus lorsque l'ordre des calculs ou la precision change.
