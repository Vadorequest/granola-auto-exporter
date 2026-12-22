# Le serveur MCP de Granola, tel qu'observé

Relevé le 22 décembre 2026 sur un compte Basic (gratuit), avec le SDK Python `mcp` 2.4.0.
Tous les exemples sont inventés. Documentation officielle :
<https://docs.granola.ai/help-center/sharing/integrations/mcp>

## Connexion

- URL : `https://mcp.granola.ai/mcp`, Streamable HTTP, version de protocole négociée `2026-07-28`.
- OAuth dans le navigateur, client enregistré dynamiquement (PKCE, sans secret). Serveur
  d'autorisation : `https://mcp-auth.granola.ai`. Portées obtenues : `mcp`, `offline_access`.
- Token d'accès valable 6 heures, accompagné d'un refresh token **remplacé à chaque renouvellement** :
  il faut enregistrer le nouveau à chaque fois.
- Vérifié dans un nouveau processus, sans navigateur : renouvellement avec un token d'accès expiré, et
  avec un token d'accès refusé par le serveur (401).

## Limites

- Basic : notes des 30 derniers jours, sans transcripts.
- Débit documenté en Basic : **`get_meetings` 10 requêtes par heure**, autres outils 2 par seconde.
  (L'ancienne indication « environ 100 requêtes par minute » n'est plus valable.)
- Limites annoncées par les outils : 5 appels `get_meetings` et 2 appels `search_meetings` simultanés
  pour l'ensemble du compte. Le format de l'erreur de débit n'a pas été observé.

## Format général

Les réponses utiles sont **un bloc de texte**, sans `structuredContent`. `get_account_info` renvoie du
JSON ; les autres outils renvoient un texte à balises qui ressemble à du XML mais n'en est pas : des
phrases destinées aux assistants IA y sont mêlées. Les attributs sont échappés (`&amp;`, `&gt;`).
Les dates sont au format ISO 8601, avec décalage horaire.

## `get_account_info`

Sans paramètre. Champs : `email`, `mcp_plan`, `active_workspace.{id, display_name}`, `workspaces`,
`mcp_note_access.scopes`, `current_time`, `timezone`.

## `list_meetings` : obsolète

Absent de `tools/list`, mais encore appelable. Sa réponse contient un avis d'obsolescence qui renvoie
vers `search_meetings`, et ne donne pas de date de modification. **Non utilisé.**

## `search_meetings`

Paramètres utilisés : `updated_after` (date ISO), `limit` (100 au maximum), `cursor`.
Sans `from_date` ni `to_date`, `updated_after` couvre tout l'historique accessible, donc 30 jours en Basic.
Autres paramètres : `query`, `keywords`, `participant`, `folder_id`, `from_date`, `to_date`,
`max_participants`, `workspace_only`, `attended_only`, `captured_by_me_only`.

```text
<pagination has_more="false" total_count="1" completion_status="exhausted" />
<meetings_data ... omitted_meeting_defaults="captured_by_me=true listed_as_participant=true is_workspace_visible=false" ...>
<meeting id="not_AbCdEf12345678" title="Point hebdo équipe" meeting_at="2026-01-05T09:00:00+01:00"
         created_at="..." updated_at="2026-01-05T09:42:10.120+01:00" folder_ids="">
<known_participants>
Alice Exemple (alice@example.com), Bob Exemple (bob@example.com)
</known_participants>
<note_headers>...</note_headers>
</meeting>
</meetings_data>
```

- **`updated_at` est fourni** pour chaque réunion.
- Un attribut absent prend la valeur annoncée par `omitted_meeting_defaults`.
- `status="empty"` : note sans contenu ni résumé.
- `summary_status="pending"` : le résumé n'est pas encore prêt, par exemple pendant la réunion.
- `captured_by_me="false"` : note prise par quelqu'un d'autre et accessible dans le workspace.
- Plusieurs captures d'un même événement sont regroupées : une seule est listée, les autres figurent
  dans `<duplicate_recordings>`, dont le contenu contient aussi une balise `<meeting id=... other_ids=...>`
  à ne pas compter comme une réunion.
- `<upcoming_meeting id="evt_...">` : événements à venir, à ignorer.

## `get_meetings`

Paramètres utilisés : `meeting_ids` (**10 au maximum par appel**), `attachments` (`"none"` pour les omettre).

```text
<not_found>Meetings not found or inaccessible: not_...</not_found>
<meetings_data from="..." to="..." count="1">
<meeting id="not_AbCdEf12345678" title="..." meeting_at="..." ends_at="..." created_at="..." updated_at="..." url="...">
<known_participants>
Alice Exemple (alice@example.com)
</known_participants>
<folders />
<private_notes>
Mes notes
</private_notes>
<summary>
### Décisions

- Exemple
</summary>
<context_for_agents>...</context_for_agents>
</meeting>
</meetings_data>
```

- `url` : page web de la note, `https://notes.granola.ai/d/{id}?utm_source=mcp`. `search_meetings` donne le même modèle
  dans `url_template`. Les liens de partage `https://notes.granola.ai/t/{uuid}`, créés par « Copy link » dans
  l'application, sont différents : aucun outil de lecture observé ne les renvoie.
- `<private_notes status="empty" />` : pas de notes ; `status="not_included"` : note d'une autre personne.
- `<summary status="empty">` : pas de résumé. Le texte de la balise est alors un message de Granola,
  pas un contenu à exporter.
- `in_progress="true"` : réunion en cours. Les sections `summary` et `private_notes` sont alors absentes.
- Les réunions ne reviennent pas dans l'ordre demandé.
- Au-delà d'une certaine taille de réponse (35 à 80 Ko annoncés), les réunions en trop sont signalées dans
  `omitted_meetings` et doivent être redemandées. Non observé jusqu'à 41 Ko.

## Ce qui fait avancer `updated_at`

- Vérifié : modifier le résumé ou le titre dans l'application Granola.
- Non vérifié : modifier uniquement les notes privées ou les participants. La relecture tournante couvre ces cas.
