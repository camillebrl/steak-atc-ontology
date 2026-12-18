# Ontology of controller–pilot exchanges

A complete, machine-readable description of what is said over the radio between an
air traffic controller and a pilot: 119 commands in 10 families, their wordings on
both sides, the values they carry (ranges, steps, ways of saying them), the possible
conditions, the compatibility rules between commands, the read-back errors, and the
real distribution of values per region of Europe.

Four uses:

1. **Browse** the ontology in a page, with no knowledge of knowledge graphs.
2. **Explore near-homonyms**: which names and words said over the radio sound alike.
3. **Generate** synthetic exchanges from the ontology file.
4. **Suggest** an edit (missing wording, wrong value…), reviewed before it goes in.

## Content

| File | Role |
|---|---|
| `atc_ontology.owl` | the ontology, in OWL 2 (RDF/XML): the reference |
| `atc_ontology.ttl` | the same, in Turtle |
| `index.html` + `ontology.js` | the ontology page (`ontology.js` is a copy of the facts of the OWL file) |
| `en.js` | English table of the page (the texts of the OWL file are in French; the page shows them in English) |
| `homonyms/` | the "Homonyms" tab: page and data (`data.js`) |
| `generate_exchanges.py` | exchange generator: an interpreter that runs what the OWL file describes |
| `contributions.json` | edits approved by the maintainer |
| `apply_contributions.py` | applies these edits to the OWL file and checks the result |
| `site.json` | address of the repository and link for sending suggestions |

## Browse

Open `index.html` in a browser (no server needed). It opens on the graph of the
ontology: one node per category (exchange, turn, command, wording, value, rule…), one
arrow per link between two categories. Clicking a node opens its sheet on the right and
unfolds its neighbours on the graph; clicking again folds them; closing the sheet goes
back to the home graph. The search finds an entry by its name or its content. Every
numeric value has a distribution chart per region, with a choice of region.

## Near-homonyms

The **Homonyms** tab shows which items of the ontology sound or look alike: waypoints,
navaids, airline telephonies, stations, airports, and the words of the phraseology.
Search an item to see its nearest neighbours as a graph; click a neighbour to move on.
The overview counts the close pairs between categories.

- **By sound**: [espeak-ng](https://github.com/espeak-ng/espeak-ng) (US English voice)
  gives the phonemes, [panphon](https://github.com/dmort27/panphon) their articulatory
  features. Distance = edit distance between the two phoneme sequences, where replacing
  a sound costs the feature gap, divided by the length of the longer one.
- **By spelling**: Levenshtein distance between the letters, divided the same way.
- Each item keeps its 6 nearest neighbours per category, within a distance of 0.3.
- Two spellings of the same name ("linden" / "lynden") are not linked: 337 pairs removed.

There is one pronunciation per item, that of an English reader: no local pronunciation
of a name. The distance says what sounds alike, not what a listener or a speech
recogniser actually confuses.

## Generate exchanges

You need [uv](https://docs.astral.sh/uv/); the script declares its only dependency
itself (`rdflib`).

```bash
uv run generate_exchanges.py -n 20                       # 20 exchanges, readable on screen
uv run generate_exchanges.py -n 100000 --out echanges.jsonl
uv run generate_exchanges.py --region fr_north -n 20     # traffic, stations, waypoints and navaids of northern France
uv run generate_exchanges.py --list-regions
uv run generate_exchanges.py --phase approach -n 20      # commands of one flight phase
uv run generate_exchanges.py --command DESCEND_FL -n 20  # main command imposed
uv run generate_exchanges.py --error value -n 20         # one read-back error per exchange
uv run generate_exchanges.py --emergency mayday -n 20    # one emergency declaration per exchange
```

**Tie the generation to a geography.** `--region` picks one of the 38 regions of
Europe. Everything the ontology knows about the region is then used: the real
distribution of levels, altitudes, headings, QNH, speeds, transponder codes, runways,
airlines and airports (ADS-B traffic), and the control stations, waypoints and navaids
located in the region. Without `--region`, every value of the domain is equally likely
and the registers cover the whole of Europe.

Examples given by `--seed 21 --region fr_north` (the script prints its labels in French:
*Contrôleur* = controller, *Pilote* = pilot):

```
Contrôleur : caen tower continue approach runway two six left Topswiss three papa quebec eight zero
Pilote     : approaching runway two six left Topswiss three papa quebec eight zero nakemiin

Contrôleur : Airfrans india seven three zero line up runway two six right surface wind three one zero degrees twelve knots
Pilote     : line up runway two six right Airfrans india seven three zero

Contrôleur : France Soleil five six uniform eight affirm descend to flight level one hundred
Pilote     : ok descending to flight level one zero zero France Soleil five six uniform eight
```

Each line of the JSONL file describes one exchange: the text of both turns (`atco_text`,
`pilot_text`), the callsign, and for each command its name, its wording, its exact values
and the identifier of its entry in the ontology (`atco_labels`, `pilot_labels`), the
condition if any, the simulated read-back error if any.

### What the generator reads in the ontology

The script is an interpreter: it holds no command, no word of aviation English, no
frequency. It reads in the ontology:

- **what to say**: the commands and their weight, the wordings, the conditions, the
  elements of a turn (greeting, closing, hesitation…);
- **which value**: the ranges, the registers (airlines, waypoints, navaids, stations,
  airports), the components of a compound value (a runway = a number and a side), its
  weighted variants, the distributions and registers of each region;
- **how to say it**: the pronunciation tables (digits, numbers, phonetic alphabet), and
  for each way of saying, the sequence of its segments ("number of thousands, in one
  word", then "thousand"…) with its condition and its frequency;
- **in which order**: the possible orders of a turn, position by position; the place of
  each element that slips in (linking "and", hesitation, request to repeat), written on
  the sheet of the element;
- **pronunciation habits**: "nine" said "niner" by some speakers, stored with the digit
  table;
- **on top**: the qualifiers attached to a command ("or greater", "for spacing", a
  vertical rate…), the controller's self-correction, the emergency declarations (mayday,
  pan pan) and how their sentences are filled in, the read-back errors.

Editing the ontology therefore changes what is generated, without touching the script:
add a word to a table, a segment to a way of saying, a position to a turn order, an
attached qualifier.

### What the script can do

Only run these descriptions: draw at random by weight, look up a word in a table, compute
a quotient or a remainder, test a condition, fill in a template, join pieces. For a few
rules it also carries the sequence of steps and reads the sets and the frequencies in the
ontology: the choice of the pilot's read-back (value alone, bare acknowledgement, turn
direction), the composition of the chain of commands, the choice of a condition.

### Known limits

The generator makes independent exchanges: it does not simulate a whole flight (chained
phases, current level and heading of the aircraft). Not produced yet: the pilot's first
call ("passing … feet"), one-word turns, and transmissions to two aircraft ("break
break"). The weight of the commands is the same in every region.

## Suggest an edit

On the page, every sheet has a **Suggest an edit** button: pick the section (controller
wordings, possible values…), write the suggestion, send it. Nothing changes on the page
at that point.

The maintainer of the ontology reviews the suggestion. If it is accepted, they copy the
line prepared by the page into `contributions.json`, then run:

```bash
uv run apply_contributions.py
```

The script applies the edit to the OWL file, records it in the ontology (category
"Modification validée", visible on the page with its author and date), regenerates the
data of the page, and runs the generator on the result. An invalid entry stops
everything: nothing is written.

Possible edits (the names in `contributions.json` are in French, as in the OWL file:
*ajouter* = add, *retirer* = remove, *corriger* = correct):

| Section (`relation`) | On which entry (`cible`) | Actions |
|---|---|---|
| `formuleePar`, `collationneePar` | a command (`cmd_…`) | add, remove a wording |
| `porteCondition` | a command or a group (`grp_…`) | add, remove a condition |
| `contientExpression`, `valeurDuRegistre` | a list (`lex_…`, `reg_…`) | add, remove a value |
| `valeursAdmises` | a numeric range (`dom_…`) | add, remove a value |
| `frequence`, `poids`, `valeur`… | any entry that carries this number | correct |

## Data sources

- **Distributions per region**: real ADS-B traffic collected by
  [adsb.lol](https://adsb.lol) ([historical data](https://www.adsb.lol/docs/open-data/historical/),
  ODbL 1.0 licence), 91 days from September 2025 to September 2026 (one week per month),
  aggregated per region.
- **Runways, airports, navaids**: [OurAirports](https://ourairports.com).
- **Airlines, waypoints, control stations**: registers named on the sheet of each list
  (section "defined in").

## Licence

To be stated by the project owner before publication: code, ontology and data do not
necessarily have the same licence. The distributions per region derive from adsb.lol
data, under the ODbL 1.0 licence (cite the source, keep the same licence for a derived
database).
