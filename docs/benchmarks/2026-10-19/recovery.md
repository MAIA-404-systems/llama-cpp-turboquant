# Reprise Phi : analyse descriptive uniquement

La serie `phi-standard` a ete interrompue par une expiration du delai HTTP pendant la chauffe du serveur candidat au debut de la paire d'identifiant 3. Les paires 0, 1 et 2 sont completes. Le serveur interrompu ne contient aucun batch mesure et aucune chauffe terminee dans le fichier de resultats. La cause precise est inconnue ; une mise en veille n'a pas ete etablie comme cause.

Le fichier original `build-speed-evidence/confirmation/phi-standard.json` est conserve sans modification. La reprise utilise le meme plan, a partir de la paire 3, pour les cinq paires restantes, dans `phi-standard-resume.json`. Elle constitue un bloc ulterieur ; elle ne retablit pas une serie continue.

La reprise s'est terminee le 20 octobre avec les huit paires mesurees au total. Les [donnees originales](validation/recovery/phi-standard.json), les [donnees de reprise](validation/recovery/phi-standard-resume.json), le plan et le journal serveur du timeout sont archives dans `validation/recovery/`. Le JSON combine conserve les 16 executions terminees et la tentative de chauffe echouee. Pour le regenerer depuis l'archive, passer ces deux chemins avec `--original` et `--resume`, puis un nouveau chemin `--output`.

Apres la fin de la reprise, executer manuellement :

```powershell
python docs/benchmarks/2026-10-19/combine-phi-recovery.py
```

Ce script ne lance aucun serveur et n'attend pas en boucle. Il refuse les fichiers encore en cours, verifie l'identite du plan, du script de mesure, de Python et de la plateforme, puis verifie que chaque paire et chaque cas sont presents une seule fois. Il conserve les mesures des deux fichiers dans `phi-standard-combined.json`, avec les chemins et empreintes SHA-256 des sources.

Les tentatives inachevees sans batch mesure sont conservees integralement dans `failed_attempts`. Le script refuse d'exclure une tentative echouee contenant un batch mesure : aucune mesure defavorable ne peut etre supprimee pour permettre la reprise. Il refuse aussi d'ecraser un fichier de sortie existant.

Les attributs Git conservent les octets des fichiers JSON et du script de reprise. Le comparateur utilise des fins de ligne LF sur toutes les plateformes pour conserver son empreinte enregistree.

Les statistiques des huit paires sont calculees pour decrire les observations. Le resultat global et chaque resume restent explicitement marques `completed=false`, `all_server_runs_completed=false`, `confirmation_eligible=false`, `throughput_improvement_supported=false` et `throughput_gain_at_least_five_percent_supported=false`. Les ratios, intervalles et tests statistiques ne constituent donc aucune confirmation de gain, meme si leurs valeurs semblent favorables. L'interruption et la reprise restent visibles dans les donnees et dans le compte rendu.
