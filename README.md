# granola-auto-exporter

Exporte automatiquement les résumés de vos réunions [Granola](https://www.granola.ai) en fichiers Markdown sur votre
Mac, et les met à jour quand vous les modifiez dans Granola. Fonctionne avec le plan gratuit.

Projet indépendant, sans lien avec Granola.

## Installer avec une IA

Ouvrez un assistant capable d'exécuter des commandes sur votre Mac, comme Claude Code, et donnez-lui ce message :

```text
Installe granola-auto-exporter sur mon Mac depuis https://github.com/Vadorequest/granola-auto-exporter.
Suis le fichier AGENTS.md du dépôt. Je ne suis pas technique : demande-moi seulement
dans quel dossier enregistrer mes réunions et à quelle fréquence les synchroniser.
```

Vous aurez deux choses à faire : répondre à ces questions, puis vous connecter à Granola dans votre navigateur.

## Installer soi-même

Il faut un Mac, un compte Granola, et soit [uv](https://docs.astral.sh/uv/getting-started/installation/), soit
Python 3.11 ou plus récent.

Placez d'abord le projet dans un dossier définitif, car le lancement automatique y fait référence. Évitez Documents,
Bureau et Téléchargements, que macOS protège. Par exemple :

```bash
git clone https://github.com/Vadorequest/granola-auto-exporter.git ~/granola-auto-exporter
cd ~/granola-auto-exporter
./install.sh
./granola-exporter setup --destination "~/Granola" --interval 60
./granola-exporter auth
./granola-exporter sync --dry-run
./granola-exporter sync
./granola-exporter install
```

`install.sh` n'installe rien en dehors du dossier du projet et ne demande aucun mot de passe.

## Commandes

| Commande | Effet |
|---|---|
| `./granola-exporter status` | Compte, dernier passage, réunions à jour, en attente ou en erreur |
| `./granola-exporter sync` | Synchronise maintenant |
| `./granola-exporter sync --dry-run` | Montre ce qui serait fait, sans rien écrire |
| `./granola-exporter setup --destination "DOSSIER" --interval MINUTES` | Modifie les réglages, ensemble ou séparément |
| `./granola-exporter auth` | Connecte ou reconnecte le compte Granola |
| `./granola-exporter install` | Active la synchronisation automatique |
| `./granola-exporter uninstall` | La désactive |

## Configuration

La commande `setup` crée `config.toml` à partir de [config.example.toml](config.example.toml), qui explique chaque
réglage. Vous pouvez aussi modifier `config.toml` à la main.

| Réglage | Par défaut | Rôle |
|---|---|---|
| `destination_dir` | à choisir | Dossier des fichiers Markdown |
| `lookback_days` | `30` | Période examinée. Le plan gratuit s'arrête à 30 jours |
| `interval_minutes` | `60` | Fréquence, parmi les diviseurs de 60 |
| `include_private_notes` | `true` | Ajoute vos notes privées à la fin des fichiers |
| `include_shared_notes` | `true` | Exporte aussi les notes d'autres personnes accessibles dans votre workspace |
| `restore_missing` | `true` | Recrée un fichier exporté que vous avez supprimé |
| `log_level` | `"INFO"` | Détail du journal |

Relancez `install` si vous changez `interval_minutes` à la main ; `setup` s'en occupe seul. Un changement de
`include_private_notes` s'applique peu à peu aux fichiers existants, en quelques passages. Si vous changez de dossier,
déplacez vous-même les anciens fichiers.

## Fonctionnement

À chaque passage, le programme demande à Granola la liste des réunions des 30 derniers jours, puis ne lit que les
nouvelles et celles dont la date de modification a changé. Il relit aussi celles vérifiées il y a le plus longtemps,
au cas où une modification lui aurait échappé.

Règles suivies :

- **Un fichier n'est réécrit que si le contenu a changé.**
- **Aucun export n'est jamais supprimé**, même si la réunion disparaît de Granola ou dépasse 30 jours.
- **Vos modifications locales sont conservées.** Si la réunion change ensuite dans Granola, votre version est d'abord
  copiée à côté, sous le nom `Titre (modifié localement 2026-01-05 09h30).md`.
- **Une réponse vide ou incomplète n'écrase rien.** L'erreur apparaît dans `status` et un nouvel essai a lieu ensuite.
- **Une réunion sans résumé attend** : son fichier est créé quand le résumé est prêt.
- Le fichier porte le titre de la réunion. Si ce nom est pris, la date est ajoutée devant, puis l'heure si nécessaire.
- Si le titre change dans Granola, le fichier est renommé.

Exemple de fichier :

```markdown
---
granola_id: "not_AbCdEf12345678"
granola_url: "https://notes.granola.ai/d/not_AbCdEf12345678"
title: "Point hebdo équipe"
date: 2026-01-05T09:00:00+01:00
attendees:
  - "Alice Exemple (alice@example.com)"
exported_at: 2026-01-05T10:00:04+01:00
---

### Décisions

- Exemple

## Mes notes privées

Exemple de note
```

Ne modifiez pas `granola_id` : il permet de retrouver le fichier d'une réunion.

`granola_url` ouvre la note sur le site de Granola, avec votre compte. Ce lien ne partage pas la note. Il est aussi
ajouté aux fichiers exportés par une version précédente. Son
fonctionnement après 30 jours en plan gratuit n'a pas été vérifié.

## Données et confidentialité

Le programme ne communique qu'avec Granola. Tout ce qui est privé est rangé dans
`~/Library/Application Support/granola-auto-exporter/`, lisible par vous seul :

| Fichier | Contenu |
|---|---|
| `oauth.sqlite3` | Accès à votre compte Granola. **Ne le partagez jamais** |
| `state.json` | État de chaque réunion |
| `logs/` | Journaux, limités à quelques Mo, sans titre ni contenu de réunion |

Les fichiers exportés contiennent vos résumés et l'adresse e-mail des participants. Choisissez leur dossier en
conséquence, surtout s'il est partagé ou synchronisé.

## Dépannage

**Commencez par `./granola-exporter status`.** Il indique la plupart des problèmes et l'emplacement du journal.

**« Connexion à Granola nécessaire ».** Lancez `./granola-exporter auth`. En arrière-plan, le programme n'ouvre jamais
le navigateur : il affiche une seule notification et attend votre reconnexion.

**macOS bloque l'accès au dossier.** Documents, Bureau, Téléchargements, iCloud Drive et les disques externes sont
protégés. `sync` peut alors marcher dans le Terminal et échouer en automatique. Le plus simple est de choisir un autre
dossier, comme `~/Granola`. Sinon, ouvrez Réglages Système > Confidentialité et sécurité > Accès complet au disque, puis
ajoutez le programme Python affiché par cette commande :

```bash
.venv/bin/python -c "import os, sys; print(os.path.realpath(sys.executable))"
```

Cette autorisation vaut pour tout ce qui utilise ce même Python.

**Une réunion n'apparaît pas.** Vérifiez qu'elle a moins de 30 jours et qu'elle appartient au workspace actif dans
l'application Granola : le programme ne voit que celui-là.

**« réunions seront lues aux prochains passages ».** C'est normal, surtout la première fois : Granola limite les
lectures à 10 par heure en plan gratuit.

**Vous avez déplacé le dossier du projet.** Supprimez `.venv`, puis relancez `./install.sh` et
`./granola-exporter install`.

## Désinstaller

```bash
./granola-exporter uninstall
```

Supprimez ensuite le dossier du projet et `~/Library/Application Support/granola-auto-exporter/`. Vos fichiers exportés
restent en place. Vous pouvez aussi révoquer l'accès « Granola Auto Exporter » auprès de Granola.

## Limites

- macOS uniquement.
- En plan gratuit : 30 derniers jours et pas de transcripts. Le programme se limite à 8 lectures par heure, de
  10 réunions au maximum, pour en laisser à vos autres outils connectés à Granola.
- Quand plusieurs personnes ont enregistré la même réunion, seule la note mise en avant par Granola est exportée.
- Les pièces jointes et captures d'écran ne sont pas exportées.
- Granola fait évoluer son serveur MCP : une mise à jour du projet peut devenir nécessaire.
- **Conditions d'utilisation de Granola : à vérifier selon votre usage.** Ce projet passe par le serveur MCP officiel,
  ouvert à « d'autres outils, y compris les vôtres », avec votre propre connexion et dans les limites annoncées. Mais la
  documentation conseille l'API payante pour les scripts et automatisations, et les
  [conditions](https://docs.granola.ai/help-center/policies/terms-of-service/user-terms-of-service) interdisent
  d'aspirer (« crawl », « scrape ») les données du service, même automatiquement. Granola n'a pas validé ce projet.

## Développement

```bash
./install.sh
.venv/bin/python -m pip install --require-hashes -r requirements-dev.lock
.venv/bin/python -m pytest
```

Les tests utilisent un faux serveur Granola et des données inventées. La récupération (`granola.py`) est séparée de
l'écriture (`sync.py`, `files.py`). Le format des réponses de Granola est décrit dans
[docs/granola-mcp.md](docs/granola-mcp.md). Les commandes qui régénèrent les fichiers `.lock` figurent dans leur en-tête.

## Phase 2

Récupérer les transcripts depuis les fichiers locaux de Granola est une piste, **pas une fonction du projet**. Deux
points sont à vérifier avant tout développement : la faisabilité technique, car ce cache est chiffré dans les versions
récentes, et la compatibilité avec les conditions d'utilisation de Granola.

## Licence

[MIT](LICENSE)
