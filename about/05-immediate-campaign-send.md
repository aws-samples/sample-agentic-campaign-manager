# Immediate campaign send

The user asks the agent to launch a campaign *now* (e.g. "Execute the
Black Friday campaign"). The orchestrator drives a **state-based
confirmation flow** through the campaign-scheduling specialist, the
user clicks "Yes, launch" in a HITL dialog, and the specialist
asynchronously invokes the campaign-executor Lambda. The Lambda
hydrates customers, fetches the SES template, and sends emails in
batches.

This page is the agent + Lambda send path. The downstream
**engagement events** (open / click / bounce) ride a separate pipeline
covered in [campaign analytics](07-campaign-analytics.md).

## Resources used

| Resource | Role |
|---|---|
| Orchestrator + `campaign_scheduling_expert` (AgentCore) | drives the confirmation state machine, invokes the executor |
| HITL `confirm_campaign_launch` (frontend tool) | Yes / No dialog with the validation summary; never asked in chat text |
| `StorageConstruct` — `CampaignTable` (DynamoDB) | `requires_confirmation` + `confirmation_status` flags gate the send |
| `CampaignValidationSkill` | pre-flight: SES sender verified, segment READY, template exists, has recipients |
| `CampaignExecutorConstruct` (Lambda) | the worker — invoked async via `lambda:Invoke` with `InvocationType=Event` |
| `StorageConstruct` — `SegmentTable`, `EmailTemplateMetadataTable`, `CustomerTable` (DynamoDB) | executor reads campaign config, segment metadata, template metadata, customer attributes |
| `StorageConstruct` — `CustomerSegmentMembershipTable` (DynamoDB) | executor Queries the `segment-customers-index` GSI for the recipient `customer_id` list (as-of-last-refresh) |
| Amazon SES (`sesv2:SendEmail` with template + EmailTags) | actual email send, configuration set attached |
| `StorageConstruct` — `EmailDeliveryTable` (DynamoDB) | per-message delivery record (sent / failed + error) |

## Flow — confirmation gate (agent in the loop)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    CS["campaign_scheduling_expert"]
    Val["CampaignValidationSkill<br/>(sender verified, segment READY,<br/>template exists, recipients > 0)"]
    DDB["DynamoDB<br/>(Campaign / Segment /<br/>Template-meta)"]
    HITL["confirm_campaign_launch<br/>(HITL dialog —<br/>campaign name, recipients, schedule)"]
    L["Campaign-executor Lambda"]

    U -- "Execute the Black Friday campaign" --> Orc
    Orc -- "campaign_scheduling_expert<br/>(execute campaign blackfriday-q4)" --> CS

    CS -- "GetItem campaign —<br/>requires_confirmation,<br/>confirmation_status" --> DDB
    DDB -- "requires_confirmation=true,<br/>status=pending" --> CS
    CS -- "validate" --> Val
    Val -- "read segment + template-meta +<br/>sender check via SES" --> DDB
    Val -- "is_valid=true,<br/>recipient_count, schedule=now" --> CS

    CS -- "confirmation_required=true,<br/>validation summary" --> Orc
    Orc --> HITL
    HITL -- "Cancel → 'Launch cancelled.'<br/>Confirm → confirmed=true" --> Orc

    Orc -- "campaign_scheduling_expert<br/>(execute, confirmed)" --> CS
    CS -- "UpdateItem campaign —<br/>confirmation_status=confirmed" --> DDB
    CS -- "lambda:Invoke<br/>(InvocationType=Event)<br/>{campaign_id, action=execute_campaign,<br/>execution_type=direct}" --> L
    L -- "202 (async accepted)" --> CS

    CS -- "SkillResponse{ok, execution_id,<br/>nav_command(campaign, EXECUTING)}" --> Orc
    Orc -- "SSE — 'Launched. Sending now…' +<br/>nav_command" --> U
```

## Flow — Lambda runs out-of-band

```mermaid
flowchart LR
    L["Campaign-executor Lambda<br/>execution_type=direct"]
    DDB["DynamoDB<br/>(Campaign / Segment / Membership /<br/>Template-meta / Customer /<br/>Delivery)"]
    SES["Amazon SES"]

    L -- "GetItem campaign + segment +<br/>template metadata" --> DDB
    DDB -- "rows" --> L

    L -- "Query segment-customers-index<br/>(KeyCondition segment_id = ?)<br/>paginate LastEvaluatedKey" --> DDB
    DDB -- "customer_id rows" --> L

    L -- "BatchGetItem CustomerTable<br/>(latest customer attributes —<br/>fresher than membership stamp)" --> DDB
    DDB -- "customer rows" --> L

    L -- "batches of 50 (BATCH_SIZE) —<br/>sesv2:SendEmail per recipient<br/>(Template + ReplacementTemplateData +<br/>EmailTags + ConfigurationSetName)" --> SES
    SES -- "MessageId or ClientError" --> L
    L -- "PutItem EmailDeliveryTable<br/>(campaign_id, customer_id,<br/>status, message_id)" --> DDB

    L -- "UpdateItem campaign —<br/>status=SENT, execution_result" --> DDB
```

## Notes

- **The confirmation flag is the gate, not the dialog.** The DDB
  `requires_confirmation` + `confirmation_status` flags on the campaign
  row are the real guard — calling `campaign_scheduling_expert` twice
  with tweaked args won't bypass them. The HITL dialog is the surface
  the user sees; the flag is what the specialist actually checks.
  Setting `confirmation_status=confirmed` is itself part of the second
  call, not the dialog click — the dialog round-trip just unblocks the
  agent to make that call.
- **Async invoke, not sync.** The specialist invokes the Lambda with
  `InvocationType=Event` so the agent turn ends in seconds even for a
  10k-recipient send. The user sees "Launched" in chat; status flips
  on the campaign row land via the executor's terminal `UpdateItem`,
  which the dashboard's resource list refresh picks up.
- **Two DynamoDB hops, by design.** The membership table's GSI is the
  **id list** — the authoritative "who is in this segment, as of the
  last refresh?" The customer cache is the **freshest attributes** at
  send time — critical when a campaign was created days before its
  launch and a recipient's email or `first_name` may have changed
  since. The membership stamp can be up to ~1 hour behind reality
  (hourly refresh cadence); the user can click "Refresh now" on the
  segment detail panel to re-evaluate before sending if it matters.
- **EmailTags carry the analytics join key.** Every `SendEmail` call
  sets `EmailTags = [{campaign_id}, {execution_id}, {batch_number},
  {send_date}, ...]`. SES propagates these tags into every event
  (delivery / open / click / bounce / complaint), and the analytics
  pipeline (next page) joins on `campaign_id`. No tags = no analytics.
- **Per-message delivery records, not per-batch.** `EmailDeliveryTable`
  gets one row per recipient with the SES `MessageId` plus a per-batch
  `execution_id`. This is the operational record (was the send
  attempted? did the SES API reject it?), separate from engagement —
  engagement events flow through Firehose → S3, not through this table.
- **Validation runs before the dialog, not after.** If the sender's
  not verified or the segment isn't READY, the specialist returns the
  failure reason before the dialog ever opens. The user sees a chat
  reply listing the broken fields and is told to fix them on the
  campaign row — re-prompting in chat for a corrected value would
  defeat the dashboard's pickers.
