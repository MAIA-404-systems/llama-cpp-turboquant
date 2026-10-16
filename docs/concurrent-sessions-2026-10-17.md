# Gestion des sessions simultanees - 17 octobre 2026

Les optimisations precedentes sont conservees sur `codex/upgrades`, commit `0422a9151` (`llama : reduce batch, sampling and server overhead`). La branche `codex/concurrent-sessions` part de ce commit et ajoute les changements decrits ici.

Le travail porte sur plusieurs requetes et flux servis simultanement par `llama-server`. Les changements sont dans le code serveur commun aux backends. Les mesures locales utilisent le CPU; aucun gain GPU ou gain global en tokens/s n'est revendique.

## Modifications

### Files de reponses independantes

Fichiers : `tools/server/server-queue.cpp` et `.h`.

Avant, toutes les reponses partageaient un vecteur. Lire une reponse parcourait les resultats des autres requetes, puis deplacait le reste du vecteur. Chaque envoi reveillait tous les lecteurs HTTP.

Maintenant, chaque identifiant de tache possede une `deque`. L'envoi retrouve directement sa file et reveille uniquement les lecteurs interesses. Pour un lecteur attendant plusieurs taches, un numero de sequence permet de conserver l'ordre global de leurs reponses. Les sous-ensembles d'identifiants, les groupes enregistres separement, les lecteurs qui se chevauchent et la diffusion a tous les clients restent pris en charge.

- La recherche ne depend plus de la quantite de resultats accumules par les autres clients.
- Une reponse deja disponible emprunte un chemin court, sans creer de condition variable ni lire l'horloge.
- Le delai d'attente utilise une echeance fixe. Le trafic d'autres sessions ne repousse plus indefiniment la verification d'une deconnexion.
- La suppression de plusieurs identifiants detruit aussi leurs resultats en attente. Auparavant, seul le retrait individuel les nettoyait.
- Les inscriptions, retraits, notifications et l'arret utilisent le meme verrou. Les pointeurs vers les lecteurs sont retires sous ce verrou avant leur destruction.

Il reste un mutex commun. Chaque tache inscrite ajoute une petite file et les informations de ses lecteurs. Les clients actifs excessivement lents peuvent encore accumuler des reponses : cette modification ne cree pas de limite globale ni de mecanisme de ralentissement du producteur.

### Tampon circulaire pour les flux reprenables

Fichier : `tools/server/server-stream.cpp`.

Apres avoir rempli les 4 Mio d'historique, l'ancien code effacait le debut d'un vecteur a chaque nouvel evenement SSE. Cela deplacait presque 4 Mio sous verrou, meme pour un ajout de 1 Kio.

Le tampon conserve maintenant une position de debut et ecrit les nouvelles donnees en au plus deux copies. La lecture reconstitue les deux portions dans une copie coherente avant de liberer le verrou. Les offsets, le signalement d'un historique perdu, le remplacement d'une conversation et l'annulation gardent leur comportement.

La reservation initiale reste de 64 Kio par session. La croissance demandee est limitee au plafond de 4 Mio, sans reserver ce plafond pour toutes les petites sessions. Les copies temporaires de lecture et la retention des conversations terminees pendant leur TTL restent presentes.

### Protection du cache d'une session active

Fichier : `tools/server/server-context.cpp`.

Une requete avec `id_slot` pouvait selectionner un creneau occupe, sauvegarder ou restaurer son cache de prompt, puis seulement constater qu'elle devait attendre. Une ancienne conversation pouvait ainsi remplacer le KV de la generation en cours.

Le serveur retourne immediatement le creneau occupe au chemin existant de mise en attente, avant toute operation sur son cache. Cela evite les copies inutiles et protege la reponse en cours.

## Mesures

Machine : Intel Core Ultra 7 155U, Windows, compilation MSVC Release statique. Reference : sources du commit `0422a9151`. Ordre des executables : avant, apres, apres, avant. Chaque lancement mesure trois repetitions de 2000 operations; les valeurs ci-dessous sont les medianes des deux medianes par version.

| Operation mesuree | Avant | Apres |
| --- | ---: | ---: |
| Envoi puis reception, une session, aucun retard accumule | 0.137 us | 0.152 us |
| Meme operation, 8 sessions dont 7 avec 256 reponses en attente | 2.972 us | 0.153 us |
| Meme operation, 64 sessions dont 63 avec 256 reponses en attente | 26.036 us | 0.141 us |
| Ajout de 1 Kio, historique deja plein de 4 Mio, une session | 274.228 us | 0.152 us |
| Meme ajout, alternance entre 8 sessions pleines | 278.729 us | 0.145 us |

Ces microbenchmarks isolent les operations serveur, sans inference. Le test de files conserve volontairement un retard important chez les autres clients. Le test de flux cible les historiques ayant atteint leur plafond. Les petits ecarts a l'echelle de quelques dizaines de nanosecondes, notamment le cas a une seule session, ne constituent pas une mesure robuste du cout d'une requete HTTP complete.

Les gains sous charge viennent de la suppression d'un travail proportionnel au retard des autres clients ou a la taille de l'historique. Ils ne multiplient pas le debit du modele par les memes facteurs. Les notifications ciblees sont verifiees par lecture du code et tests concurrents; aucun chiffre separe de cout des reveils n'est annonce.

## Validation effectuee

- Compilation de `llama-server`, `test-server-queue` et `test-server-stream` : reussie.
- CTest : `test-server-queue`, `test-server-stream`, `test-batch-alloc` et `test-sampling` passent, soit 4 suites sur 4.
- Files : ordre FIFO entre taches, lectures de sous-ensembles, suppression et destruction des resultats, diffusion, delai sous trafic continu, 32 lecteurs et 3200 reponses, lecteurs partages et desinscription pendant une attente.
- Flux : lecture par offset, plusieurs bouclages, gros ajout depassant le plafond, offset perdu, remplacement, annulation et lecture simultanee pendant le franchissement du plafond.
- Verification HTTP avec `stories260K.gguf`, 4 creneaux et 8 clients : 24 requetes melangeant streaming et reponses completes, toutes identiques a leurs references deterministes.
- Annulation HTTP de 4 flux pendant 8 autres requetes : les 8 reponses restent correctes et les creneaux redeviennent libres.
- Reproduction du cache occupe : mettre B en cache, generer A, puis soumettre B pendant une nouvelle generation A. La reference modifie la reponse A; la version corrigee conserve exactement son texte et ses 256 tokens. Le journal confirme que B a effectivement ete differe.
- Les nouveaux tests de nettoyage et de delai echouent sur les sources de reference et passent sur la version corrigee.
- Relecture independante des verrous et des indices du tampon : aucune regression concrete identifiee; les cas de reveil et de bouclage concurrent ont ensuite ete renforces.
- Syntaxe Python et `git diff --check` : reussis.

Le test pytest `test_completion_busy_slot_preserves_prompt_cache` est ajoute dans la suite existante. Cette suite pytest complete n'a pas ete executee : ses dependances ne sont pas installees localement. Son scenario et les controles HTTP supplementaires ont ete executes par le script autonome ci-dessous, qui utilise uniquement la bibliotheque standard Python.

Les kernels GGML et les codecs TurboQuant ne sont pas modifies. Les tests complets de backends et les essais NVIDIA, AMD et Intel GPU ne sont pas executes pour cette branche. Les mesures HTTP sur le tres petit modele servent a verifier les reponses et l'isolation, pas a extrapoler un debit sur de grands GGUF.

## Reproduction

Construire avec les tests et le serveur actives. Sous Windows, utiliser `BUILD_SHARED_LIBS=OFF` pour ces tests internes.

```powershell
cmake --build build-perf-audit --config Release --target llama-server test-server-queue test-server-stream --parallel 4
ctest --test-dir build-perf-audit -C Release --output-on-failure -R '^(test-server-queue|test-server-stream|test-batch-alloc|test-sampling)$'
build-perf-audit/bin/Release/test-server-queue.exe --bench 2000
build-perf-audit/bin/Release/test-server-stream.exe --bench 2000
python tools/server/tests/check-concurrent-sessions.py build-perf-audit/bin-concurrent/Release/llama-server.exe build-perf-audit/concurrency-final.json --model models/stories260K.gguf
```

Le script HTTP choisit un port local libre, demarre son propre processus puis l'arrete. Il produit un JSON de resultats et un journal serveur. Il est destine au petit modele `stories260K.gguf`; les differences numeriques entre tailles de batch sur d'autres modeles peuvent necessiter des criteres de comparaison adaptes.

Dans cet espace de travail, l'executable corrige est `build-perf-audit/bin-concurrent/Release/llama-server.exe`. Ce dossier de sortie distinct evite de remplacer l'executable deja utilise par le serveur ouvert. Les comparaisons de microbenchmarks utilisent les sources originales conservees dans `build-perf-audit/concurrency-baseline` et les memes sources de tests. Les fichiers de travail et journaux de `build-perf-audit` ne sont pas versionnes.

Resultats locaux : `concurrency-bench-queue.json`, `concurrency-bench.json` (mesures de flux), `concurrency-before.json`, `concurrency-final.json`, `concurrency-baseline-gates.log`, `concurrency-ctest.log` dans `build-perf-audit`.

## Pistes restantes

1. Selectionner une tache reellement executable dans la file differee : le premier element peut viser un autre creneau occupe ou demander plusieurs creneaux enfants. La correction doit tenir compte des identifiants de creneaux reboucles et du nombre de creneaux libres.
2. Repartir le traitement des longs prompts entre les creneaux pour reduire l'attente du premier token des autres clients. Il faut conserver les contraintes des checkpoints, des LoRA et des prompts non fractionnables.
3. Ajouter un budget global pour les historiques reprenables et une politique explicite pour les lecteurs lents. Le plafond actuel est par conversation, pas par serveur.
4. Mesurer sur de grands GGUF le debit agrege, le temps du premier token, la latence entre tokens et la memoire avec 1, 2, 4, 8 puis 16 requetes, sur chaque backend GPU vise. Ajuster ensuite le batching, le nombre de creneaux et le cache KV selon ces resultats.

Ces pistes ne sont pas implementees dans cette branche.
