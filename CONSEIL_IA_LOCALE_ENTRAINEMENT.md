# Conseiller local pour l'entraînement en course à pied

## Recommandation en bref

Ne commence pas par « entraîner » (fine-tuner) un modèle. Avec les données actuelles, construis plutôt un assistant local qui :

1. calcule les indicateurs d'entraînement à partir du CSV avec du code déterministe ;
2. utilise un modèle de langage local pour expliquer ces indicateurs et proposer un brouillon de programme ;
3. s'appuie sur tes objectifs, ta disponibilité, tes sensations et des références d'entraînement fiables ;
4. te demande les informations manquantes au lieu de les inventer.

Le CSV est une bonne base de départ pour un prototype, pas un historique suffisant pour apprendre automatiquement quel programme te convient.

## Ce que contient actuellement le fichier

`i700361_activities.csv` contient 309 activités : 187 courses, 118 sorties à vélo et 4 marches, du 19 mars au 9 décembre 2026. Pour les courses, la distance, le temps, la fréquence cardiaque moyenne et la charge d'entraînement sont présents. Le RPE n'est renseigné que pour 5 courses et la fréquence cardiaque au repos pour 75. Il n'y a pas de notes de séance.

Il manque notamment les objectifs de course et leurs dates, les séances prévues, la disponibilité hebdomadaire, le sommeil, les douleurs/blessures, les sensations et le contexte (terrain, météo, dénivelé ressenti). Sans ces éléments, l'assistant ne peut pas établir de manière fiable une charge tolérable ou distinguer une sortie facile d'une sortie difficile.

## Pourquoi pas de fine-tuning maintenant ?

- 187 exemples ne suffisent pas à apprendre un profil d'entraînement robuste, et le CSV ne contient pas les réponses attendues (« le bon plan ») pour chaque situation.
- Les données évoluent chaque semaine : réentraîner un modèle à chaque export serait inutilement compliqué.
- Un modèle de langage n'est pas un bon calculateur de kilomètres, d'allures, de zones ou de charge. Ces calculs doivent être explicites, testables et reproductibles.
- Les données personnelles d'entraînement se prêtent mieux à une analyse locale qu'à un envoi à un service externe.

Un fine-tuning pourrait être réévalué plus tard si tu accumules beaucoup de cas structurés associant contexte, décision prise et résultat observé. Il servirait alors à adapter le style ou le format des recommandations, pas à remplacer l'analyse des données ni un coach.

## Architecture conseillée

### 1. Analyse des activités, sans IA

Lire le CSV, filtrer les types d'activité et normaliser les unités. Calculer par semaine, avec une définition stable :

- kilomètres, durée et dénivelé de course ;
- nombre de sorties et durée de la sortie la plus longue ;
- répartition des intensités à partir de données documentées, sans supposer que la fréquence cardiaque seule décrit parfaitement l'effort ;
- évolution de la charge récente, avec une alerte si les données sont insuffisantes ;
- vélo comme activité complémentaire, séparée du volume de course.

Conserver les activités sources et leurs dates. Valider les conversions et les valeurs manquantes par des tests. Une petite base SQLite peut faciliter les agrégations, mais n'est pas indispensable au premier prototype.

### 2. Modèle local pour dialoguer et rédiger

Réutiliser l'approche locale déjà expérimentée dans `RAG-llama` : serveur de modèle local et application Python. Le modèle Qwen 2.5 3B déjà configuré est un point de départ pour tester l'intégration, mais sa qualité de conseil sportif doit être évaluée. Compare-le à un modèle instruct plus récent ou plus grand quantifié si ton matériel le permet. Le matériel n'étant pas précisé, mesure mémoire et vitesse avant de choisir.

Ne donne pas au modèle les 309 lignes brutes à chaque question. Fournis-lui plutôt un résumé calculé (par exemple les semaines récentes, les tendances et la qualité des données), plus les objectifs et contraintes déclarés par toi. Il peut rédiger et expliquer; le code reste responsable des chiffres.

### 3. Connaissances fiables et traçables

Ajouter éventuellement un petit RAG sur des documents de référence choisis (principes de planification, définitions de zones, consignes médicales officielles) et sur tes propres notes de séances. Afficher les sources utilisées. Le RAG retrouve de l'information, mais ne valide pas qu'un plan soit approprié pour toi.

### 4. Informations à saisir par toi

Avant de générer un plan, demander au minimum :

- course cible, date, distance et objectif réaliste ;
- jours disponibles, durée maximale et entraînements préférés ;
- niveau actuel et historique récent de course ;
- douleurs, blessure ou reprise après arrêt ;
- fatigue et ressenti, idéalement après chaque séance (RPE simple, par exemple 1–10).

Ne pas déduire une absence de blessure, de fatigue ou de contrainte d'un champ vide.

## Garde-fous indispensables

- Présenter les séances comme des propositions à valider, pas comme une prescription médicale ou une garantie de résultat.
- En cas de douleur, de maladie ou de fatigue inhabituelle, recommander de réduire/arrêter la séance et de demander conseil à un professionnel de santé si nécessaire.
- Ne pas augmenter automatiquement la charge sur la base d'un seul indicateur ou d'une formule arbitraire.
- Signaler quand les données sont trop incomplètes, contradictoires ou récentes pour conclure.
- Garder le CSV, l'index et les échanges sur la machine; ne pas exposer les identifiants d'activité dans les réponses ou les journaux.

## Plan de réalisation pragmatique

1. **Compléter le journal** pendant quelques semaines : objectifs, séances prévues/réalisées, RPE, fatigue, sommeil et douleur (sans diagnostic).
2. **Faire un rapport hebdomadaire sans LLM** : volume, fréquence, sortie longue, répartition des efforts et données manquantes.
3. **Ajouter un assistant en lecture seule** qui répond aux questions sur le rapport et cite les données utilisées.
4. **Générer un brouillon de semaine** seulement après saisie de l'objectif et des contraintes, puis comparer le brouillon aux plans d'un coach ou à tes décisions réelles.
5. **Évaluer avant d'automatiser** : vérifier les calculs sur des semaines connues, contrôler que le modèle n'invente pas de chiffres et noter si les propositions sont réalistes. Ne pas laisser l'assistant modifier ou pousser un plan dans un calendrier sans confirmation.

### Choix recommandé

Commence par les étapes 1 et 2, puis branche un modèle local comme interface en français. C'est plus simple à maintenir, plus facile à vérifier et plus adapté à un historique personnel qui va grandir que de fine-tuner un modèle tout de suite.
