# Scheduled campaign send

Same destination as [immediate send](05-immediate-campaign-send.md) —
emails leave through SES via the campaign-executor Lambda — but the
*trigger* is an EventBridge rule that fires at the user's chosen time.
At fire time the executor runs end-to-end without an agent in the loop.

What's different from immediate send: an EventBridge rule replaces the
synchronous `lambda:Invoke`, the campaign sits in `status=SCHEDULED`
between agent turn and fire time, and the executor reads
**latest-snapshot** customer attributes from DynamoDB at *fire* time —
not at schedule time. That last point is load-bearing: a campaign
scheduled today for tomorrow uses tomorrow's attributes.

## Resources used

| Resource | Role |
|---|---|
| Orchestrator + `campaign_scheduling_expert` | confirmation flow + cron expression + EventBridge calls |
| HITL `confirm_campaign_launch` | same Yes / No dialog as immediate send, parameterised with the schedule time |
| `StorageConstruct` — `CampaignTable` | confirmation flag, `scheduling` payload (rule name + ARN + cron + status), `status=SCHEDULED` |
| `CampaignValidationSkill` | pre-flight (sender, segment, template, recipients) |
| EventBridge (default bus) | the rule (`PutRule` with `cron(...)`) and the Lambda target (`PutTargets`) |
| `CampaignExecutorConstruct` (Lambda) | identical to the immediate path — receives `execution_type=scheduled` instead of `direct` |
| Downstream DynamoDB / S3 / SES | identical to immediate send |

## Flow — schedule turn (agent in the loop)

```mermaid
flowchart LR
    U(["Browser (SPA)"])
    Orc["Orchestrator"]
    CS["campaign_scheduling_expert"]
    Val["CampaignValidationSkill<br/>(sender, segment READY,<br/>template, recipients)"]
    DDB["DynamoDB<br/>(CampaignTable)"]
    HITL["confirm_campaign_launch<br/>(HITL dialog with<br/>schedule_time)"]
    EB["EventBridge<br/>(default bus)"]
    L["Campaign-executor Lambda<br/>(target ARN)"]

    U -- "Schedule Black Friday<br/>for Fri 09:00 UTC" --> Orc
    Orc -- "schedule_campaign_delivery<br/>(campaign_id, schedule_time, tz)" --> CS

    CS -- "GetItem campaign —<br/>confirmation flag check" --> DDB
    DDB -- "requires_confirmation=true,<br/>status=pending" --> CS
    CS -- "validate" --> Val
    Val -- "is_valid=true" --> CS

    CS -- "confirmation_required=true,<br/>schedule + validation summary" --> Orc
    Orc --> HITL
    HITL -- "Cancel → 'Cancelled. Stop.'<br/>Confirm → confirmed=true" --> Orc

    Orc -- "schedule_campaign_delivery<br/>(..., confirmed)" --> CS
    CS -- "UpdateItem —<br/>confirmation_status=confirmed" --> DDB

    CS -- "build cron from<br/>schedule_time + tz<br/>PutRule(Name=campaign-{id}-{nonce},<br/>ScheduleExpression=cron(...))" --> EB
    CS -- "PutTargets(Rule, Lambda ARN,<br/>Input={campaign_id, action=execute_campaign,<br/>execution_type=scheduled, scheduled_time, rule_name})" --> EB
    EB -. "rule targets executor" .-> L

    CS -- "UpdateItem campaign —<br/>status=SCHEDULED,<br/>scheduling={rule_name, rule_arn,<br/>cron, status}" --> DDB

    CS -- "SkillResponse{ok, rule_arn,<br/>scheduled_time, nav_command}" --> Orc
    Orc -- "SSE — 'Scheduled for Fri 09:00 UTC.'" --> U
```

## Flow — fire time (no agent involved)

```mermaid
flowchart LR
    EB["EventBridge<br/>(default bus)"]
    L["Campaign-executor Lambda<br/>execution_type=scheduled<br/>(same logic as immediate send)"]
    Down["Downstream<br/>(see immediate-campaign-send)"]
    DDB["DynamoDB<br/>(Campaign / Segment / Membership /<br/>Template-meta / Customer / Delivery)"]
    SES["Amazon SES<br/>(SendEmail with EmailTags)"]

    EB -- "invoke at fire time<br/>(target Input payload)" --> L

    L -- "read campaign /<br/>segment / template metadata" --> DDB
    L -- "Query segment-customers-index<br/>for the recipient list<br/>(as of last refresh)" --> DDB
    L -- "BatchGet customers<br/>(latest attributes at FIRE time,<br/>not schedule time)" --> DDB
    L -- "SES SendEmail × N<br/>with EmailTags" --> SES
    L -- "PutItem EmailDeliveryTable<br/>per message" --> DDB
    L -- "UpdateItem campaign —<br/>status=SENT" --> DDB

    L -. "send + delivery flow<br/>identical to immediate path" .-> Down
```

## Notes

- **The rule input is the message contract.** EventBridge fires by
  delivering the rule's static `Input` payload to the Lambda — there's
  no agent context at fire time. Anything the executor needs must be
  in that payload (only `campaign_id` matters; the executor re-reads
  everything from DDB at fire time). The `rule_name` is also passed so
  the executor can self-disable a one-shot rule after running.
- **Rule names are uniquified.** Format is
  `campaign-{campaign_id}-{8-char-nonce}`. EventBridge `PutRule` is
  idempotent on name, so the nonce prevents a re-schedule from
  silently overwriting a previous schedule for the same campaign. The
  cancellation path lists rules matching the prefix and deletes them.
- **Latest-snapshot attribute reads at fire time, not schedule time.**
  When the user scheduled the campaign, customer attributes (email,
  `first_name`, preferences) may have moved by fire time. The
  executor's `BatchGetItem` on `CustomerTable` runs in the same Lambda
  invocation as the SES send — so attributes are as fresh as the
  iceberg→DDB sync's lag at the moment of the send. The recipient
  *id list* comes from the membership GSI and reflects the last
  hourly refresh (or the last manual "Refresh now") — up to one
  hour behind reality, by design. If a scheduled campaign needs
  millisecond-fresh membership, the user clicks "Refresh now"
  before fire time.
- **Confirmation flag is checked the same way as immediate send.** The
  state-based gate doesn't care whether the second call is a
  `schedule` or `execute_now`. The dialog payload differs (it shows
  the scheduled time), but the DDB flag mechanism is shared.
- **Cancellation is a separate flow.** The user saying "cancel the
  Black Friday schedule" routes to `cancel_campaign_schedule` (also on
  the scheduling expert), which lists rules matching
  `campaign-{id}-*`, calls `RemoveTargets` + `DeleteRule` on each, and
  flips `status` back to DRAFT. Not in the diagram above to keep it
  focused on the happy path.
- **No retry / DLQ on the EventBridge → Lambda hop.** Failures inside
  the executor (SES throttle, malformed template) are recorded per
  message in `EmailDeliveryTable`. EventBridge itself doesn't retry the
  Lambda invoke beyond AWS's default async retry, and there's no DLQ
  wired. For demo scale this is fine; production would want one.
