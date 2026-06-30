# Resource CRUD — campaigns, templates, customers

The agent-driven create / edit / delete flows for the three "simple"
resources, where the work is mostly DynamoDB writes (and SES writes
for templates). Segments are *not* covered here — their create flow
involves an Athena query and lives in
[segment creation](01-segment-creation.md).

What this page covers:

- **Create / edit via HITL form.** Most create + edit turns surface a
  `collect_campaign_fields` / `collect_customer_fields` form rather
  than asking field-by-field in chat.
- **Delete via HITL confirm dialog.** Every delete is gated by a
  `confirm_delete` Yes/No dialog before the specialist runs.
- **Dashboard form re-entry.** The user clicking **Edit** on a row in
  the dashboard fires the agent with `forwardedProps.campaign_form_submission`
  — values are already authoritative, so the agent skips the form and
  goes straight to validation + write.

## Resources used

| Resource | Role |
|---|---|
| Frontend HITL tools (`collect_campaign_fields`, `collect_customer_fields`, `confirm_delete`, `select_option`) | renders forms / dialogs inline in chat; round-trips the user's response back as the tool result |
| Orchestrator (AgentCore) | routes create / edit / delete to the right specialist; gates deletes on `confirm_delete` |
| `campaign_management_expert` / `email_template_expert` / `customer_segmentation_expert` | runs the actual DDB / SES write |
| `StorageConstruct` — `CampaignTable` / `CustomerTable` / `EmailTemplateMetadataTable` (DynamoDB) | persistent rows |
| Amazon SES (`sesv2:CreateEmailTemplate` / `UpdateEmailTemplate` / `DeleteEmailTemplate`) | template body + subject; metadata DDB row decouples template identity from SES |
| Iceberg customer lake (S3 + Athena) | customer create / update writes the row to Iceberg via the segmentation skill |
| `nav_command` — frontend `NavigationConsumer` | every specialist return drives the dashboard tab + detail panel; consumed once per `nonce` |

## Flow — CREATE (campaign or customer)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    Form["collect_campaign_fields<br/>/ collect_customer_fields<br/>(HITL form)"]
    Spec["Specialist<br/>(campaign / customer expert)"]
    DDB["DynamoDB<br/>(Campaign / Customer)"]

    U -- "'Create a Black Friday campaign<br/>for plan=premium customers'" --> Orc
    Orc -- "render HITL form" --> Form
    Form -- "form submission<br/>(name, segment_id,<br/>template_name, ...)" --> Orc
    Orc -- "campaign_management_expert<br/>(create with values)" --> Spec
    Spec -- "PutItem campaign<br/>(status=DRAFT,<br/>requires_confirmation=true)" --> DDB
    Spec -- "SkillResponse{campaign_id, ...,<br/>nav_command(campaign, CREATED)}" --> Orc
    Orc -- "SSE — chat reply +<br/>nav_command" --> U
    U -. "open Campaigns tab,<br/>focus new row" .-> U
```

## Flow — EDIT (dashboard re-entry, all resources)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator<br/>(values authoritative —<br/>skip collect_*_fields)"]
    Spec["Specialist<br/>(template / campaign /<br/>customer expert)"]
    SES["Amazon SES"]
    DDB["DynamoDB<br/>(Template-meta /<br/>Campaign / Customer)"]

    U -- "dashboard Edit click —<br/>forwardedProps.campaign_form_submission" --> Orc
    Orc -- "email_template_expert<br/>(update with values)" --> Spec
    Spec -- "UpdateEmailTemplate<br/>(subject, html, text)" --> SES
    Spec -- "UpdateItem template-metadata<br/>(description, tags, updated_at)" --> DDB
    Spec -- "SkillResponse{nav_command(template, UPDATED)}" --> Orc
    Orc -- "SSE — short confirmation +<br/>nav_command" --> U
    U -. "refresh detail panel" .-> U
```

## Flow — DELETE (gated by HITL confirm)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    Spec["Specialist<br/>(matching resource expert)"]
    Confirm["confirm_delete<br/>(Yes / No dialog)"]
    SES["Amazon SES"]
    DDB["DynamoDB<br/>(Template-meta /<br/>Campaign / Membership)"]
    Ice["Iceberg + Athena<br/>(customer lake)"]

    U -- "'Delete the Hamburg segment'<br/>(or campaign / template / customer)" --> Orc
    Orc -- "lookup id if needed (find / list)" --> Spec
    Spec -- "data with id" --> Orc
    Orc --> Confirm
    Confirm -- "confirmed=true" --> Orc
    Orc -- "delete_*_tool with id" --> Spec

    Spec -- "template:<br/>DeleteEmailTemplate" --> SES
    Spec -- "template:<br/>DeleteItem template-metadata" --> DDB
    Spec -- "campaign:<br/>DeleteItem campaign<br/>(or status=DELETED tombstone)" --> DDB
    Spec -- "customer:<br/>DELETE FROM customers<br/>WHERE customer_id = ?" --> Ice
    Spec -- "customer:<br/>drop membership rows<br/>for customer_id" --> DDB

    Spec -- "SkillResponse{nav_command(resource, DELETED)}" --> Orc
    Orc -- "SSE — 'Deleted.' +<br/>nav_command" --> U
    U -. "refresh list,<br/>close detail panel" .-> U
```

## Notes

- **Create + edit always go through a form when fields are missing.**
  The orchestrator prompt forbids field-by-field chat collection — it
  must call `collect_campaign_fields` (or `_customer_fields`) and let
  the user fill the form. Single-field tweaks the user makes from the
  dashboard's inline edit follow the *forwardedProps* path instead, so
  they don't see the form again.
- **`confirm_delete` is mandatory.** The orchestrator's system prompt
  *refuses* to route a delete request to a specialist's
  `delete_*_tool` without a prior `confirm_delete{confirmed: true}`.
  This is the same pattern as campaign launch — the dialog asks, never
  the chat. The dialog payload also surfaces context like *"this
  segment is referenced by 2 active campaigns"* so the user can decide
  with the cascade in mind.
- **Template identity is decoupled from SES.** The SES `Template`
  resource holds subject + body; the `EmailTemplateMetadataTable`
  DynamoDB row holds description, tags, owner, timestamps. Both are
  written together. The decoupling lets the system list / search /
  filter templates without an SES round-trip per row, and survives a
  template body being deleted in SES out-of-band.
- **Customer writes go to Iceberg directly.** `customer_segmentation_expert`
  writes through Athena to the Iceberg `customers` table — Iceberg is
  the source of truth. The DDB customer cache catches up via the
  iceberg-to-DDB sync Lambda on S3 events with a few-second lag; the
  campaign executor reads the cache for hot-path sends, while UI reads
  go to Iceberg directly (see [customer profile](02-customer-profile.md)).
- **`nav_command` is per-tool, not per-turn.** Every successful
  specialist tool result attaches a `nav_command{type, id, action,
  refresh, nonce}`. The frontend's `NavigationConsumer` consumes each
  by `nonce` — applying the navigation, refreshing the relevant list,
  then marking the nonce consumed so a re-render doesn't double-fire.
  This is what makes "create" feel like an action that *does* something
  to the dashboard rather than just a chat reply.
- **What this page does not cover.** Segment lifecycle (create / refresh
  / rename / SQL edits) is in [segment creation](01-segment-creation.md);
  segment EDA is in [segment EDA](03-segment-eda.md). Campaign
  *launching* (immediate or scheduled send) is in
  [immediate campaign send](05-immediate-campaign-send.md) and
  [scheduled campaign send](06-scheduled-campaign-send.md).
