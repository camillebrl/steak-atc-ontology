# Ontologie des échanges contrôleur – pilote

Une description complète, lisible par une machine, de ce qui se dit à la radio
entre un contrôleur aérien et un pilote : 119 commandes rangées en 10 familles,
leurs formulations des deux côtés, les valeurs qu'elles portent (plages, pas,
façons de les prononcer), les conditions possibles, les règles de compatibilité
entre commandes, les erreurs de collationnement, et la répartition réelle des
valeurs par région d'Europe.

Trois usages :

1. **Consulter** l'ontologie dans une page, sans rien connaître aux graphes de
   connaissances.
2. **Générer** des échanges synthétiques à partir du fichier de l'ontologie.
3. **Proposer** une modification (formulation manquante, valeur fausse…), relue
   avant d'être intégrée.

## Contenu du dossier

| Fichier | Rôle |
|---|---|
| `atc_ontology.owl` | l'ontologie, au format OWL 2 (RDF/XML) — la référence |
| `atc_ontology.ttl` | la même, en syntaxe Turtle |
| `index.html` + `ontology.js` | la page de consultation (`ontology.js` est une copie des faits du fichier OWL) |
| `en.js` | table d'anglais de la page (les textes du fichier OWL sont en français ; la page les affiche en anglais) |
| `generate_exchanges.py` | générateur d'échanges : un interprète qui exécute ce que décrit le fichier OWL |
| `contributions.json` | modifications validées par le responsable |
| `apply_contributions.py` | applique ces modifications au fichier OWL et vérifie le résultat |
| `site.json` | adresse du dépôt et lien d'envoi des propositions |

## Consulter

Ouvrir `index.html` dans un navigateur (aucun serveur n'est nécessaire). La
page est en anglais. Elle s'ouvre sur le graphe de l'ontologie : un nœud par
catégorie (échange, tour de parole, commande, formulation, valeur, règle…), une
flèche par lien entre deux catégories. Cliquer un nœud ouvre sa fiche à droite et
déplie ses voisins sur le graphe ; recliquer le replie ; fermer la fiche ramène
au graphe d'accueil. La recherche trouve une fiche par son nom ou son contenu.
Chaque valeur chiffrée a un graphique de répartition par région, avec choix de la
région.

## Générer des échanges

Il faut [uv](https://docs.astral.sh/uv/) ; le script déclare lui-même sa seule
dépendance (`rdflib`).

```bash
uv run generate_exchanges.py -n 20                       # 20 échanges, lisibles à l'écran
uv run generate_exchanges.py -n 100000 --out echanges.jsonl
uv run generate_exchanges.py --region fr_north -n 20     # trafic, stations, points et balises du Nord de la France
uv run generate_exchanges.py --list-regions
uv run generate_exchanges.py --phase approach -n 20      # commandes d'une phase de vol
uv run generate_exchanges.py --command DESCEND_FL -n 20  # commande principale imposée
uv run generate_exchanges.py --error value -n 20         # une erreur de collationnement par échange
uv run generate_exchanges.py --emergency mayday -n 20    # une déclaration d'urgence par échange
```

**Lier la génération à une géographie.** `--region` choisit une des 38 régions
d'Europe. Tout ce que l'ontologie sait de la région est alors utilisé : la
répartition réelle des niveaux, altitudes, caps, QNH, vitesses, codes
transpondeur, pistes, compagnies et aéroports (trafic ADS-B), et les stations
de contrôle, points de navigation et balises situés dans la région. Sans
`--region`, chaque valeur du domaine a la même chance et les registres sont
ceux de toute l'Europe.

Exemples produits par `--seed 21 --region fr_north` :

```
Contrôleur : caen tower continue approach runway two six left Topswiss three papa quebec eight zero
Pilote     : approaching runway two six left Topswiss three papa quebec eight zero nakemiin

Contrôleur : Airfrans india seven three zero line up runway two six right surface wind three one zero degrees twelve knots
Pilote     : line up runway two six right Airfrans india seven three zero

Contrôleur : France Soleil five six uniform eight affirm descend to flight level one hundred
Pilote     : ok descending to flight level one zero zero France Soleil five six uniform eight
```

Chaque ligne du fichier JSONL décrit un échange : le texte des deux tours
(`atco_text`, `pilot_text`), l'indicatif, et pour chaque commande son nom, sa
formulation, ses valeurs exactes et l'identifiant de sa fiche dans l'ontologie
(`atco_labels`, `pilot_labels`), la condition éventuelle, l'erreur de
collationnement simulée éventuelle.

### Ce que le générateur lit dans l'ontologie

Le script est un interprète : il ne contient ni commande, ni mot d'anglais
aéronautique, ni fréquence. Il lit dans l'ontologie :

- **quoi dire** : les commandes et leur poids, les formulations, les
  conditions, les éléments d'un tour (salutation, clôture, hésitation…) ;
- **quelle valeur** : les plages, les registres (compagnies, points, balises,
  stations, aéroports), les composantes d'une valeur composée (une piste = un
  numéro et un côté), ses variantes pondérées, les répartitions et les
  registres de chaque région ;
- **comment la dire** : les tables de prononciation (chiffres, nombres,
  alphabet phonétique), et pour chaque façon de dire la suite de ses morceaux
  (« nombre de milliers, en un mot », puis « thousand »…) avec sa condition et
  sa fréquence ;
- **dans quel ordre** : les ordres possibles d'un tour de parole, position par
  position ; la place de chaque élément qui s'y glisse (liaison « and »,
  hésitation, demande de répétition), écrite sur la fiche de l'élément ;
- **habitudes de prononciation** : « nine » dit « niner » par certains
  locuteurs, rangé avec la table des chiffres ;
- **en plus** : les précisions greffées à une commande (« or greater », « for
  spacing », un taux vertical…), l'auto-correction du contrôleur, les
  déclarations d'urgence (mayday, pan pan) et le remplissage de leurs phrases,
  les erreurs de collationnement.

Modifier l'ontologie change donc ce qui est généré, sans toucher au script :
ajouter un mot à une table, un morceau à une façon de dire, une position à un
ordre de tour, une précision greffée.

### Ce que le script sait faire

Seulement exécuter ces descriptions : tirer au sort selon un poids, chercher un
mot dans une table, calculer un quotient ou un reste, tester une condition,
remplir un gabarit, mettre bout à bout. Pour quelques règles, il porte aussi le
déroulé du raisonnement et lit dans l'ontologie les ensembles et les
fréquences : le choix du collationnement du pilote (valeur seule, accusé sec,
sens de virage), la composition de la chaîne de commandes, le choix d'une
condition.

### Limites connues

Le générateur produit des échanges indépendants : il ne simule pas un vol
entier (phases enchaînées, niveau et cap courants de l'avion). Ne sont pas
encore produits : le premier appel du pilote (« passing … feet »), les tours
réduits à un mot et les transmissions à deux avions (« break break »). Le
poids des commandes est le même dans toutes les régions.

## Proposer une modification

Sur la page, chaque fiche a un bouton **Proposer une modification** : on choisit
la rubrique (formulations du contrôleur, valeurs possibles…), on écrit sa
proposition, on l'envoie. Rien ne change sur la page à ce moment-là.

Le responsable de l'ontologie relit la proposition. S'il l'accepte, il recopie
la ligne préparée par la page dans `contributions.json`, puis lance :

```bash
uv run apply_contributions.py
```

Le script applique la modification au fichier OWL, l'inscrit dans l'ontologie
(catégorie « Modification validée », visible sur la page avec son auteur et sa
date), régénère les données de la page, et fait tourner le générateur sur le
résultat. Une entrée invalide arrête tout : rien n'est écrit.

Modifications possibles :

| Rubrique (`relation`) | Sur quelle fiche (`cible`) | Actions |
|---|---|---|
| `formuleePar`, `collationneePar` | une commande (`cmd_…`) | ajouter, retirer une formulation |
| `porteCondition` | une commande ou un groupe (`grp_…`) | ajouter, retirer une condition |
| `contientExpression`, `valeurDuRegistre` | une liste (`lex_…`, `reg_…`) | ajouter, retirer une valeur |
| `valeursAdmises` | une plage numérique (`dom_…`) | ajouter, retirer une valeur |
| `frequence`, `poids`, `valeur`… | toute fiche qui porte ce nombre | corriger |

## Sources des données

- **Répartitions par région** : trafic réel ADS-B collecté par
  [adsb.lol](https://adsb.lol) ([données historiques](https://www.adsb.lol/docs/open-data/historical/),
  licence ODbL 1.0), 91 jours de septembre 2025 à septembre 2026 (une semaine
  par mois), agrégés par région.
- **Pistes, aéroports, balises** : [OurAirports](https://ourairports.com).
- **Compagnies, points de navigation, stations de contrôle** : registres
  cités sur chaque fiche de liste (rubrique « défini dans »).

## Licence

À préciser par le responsable du projet avant publication : code, ontologie et
données n'ont pas forcément la même licence. Les répartitions par région sont
dérivées des données adsb.lol, sous licence ODbL 1.0 (citer la source, garder
la même licence pour une base dérivée).
