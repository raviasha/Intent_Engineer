# Capture intent from the working conversation

Use after accepted setup, including an existing graph with no relevant source intent. Keep
first-use setup/deferral behavior intact. The working agent interprets the conversation and
calls the public tools; hooks provide the reminder, not independent semantic extraction.

## Establish the foundation once and check it every turn

When `scope_review.state=capture`, save the first supported purpose as `PRODUCT_INTENT`
in the setup chat or, after setup, the first working conversation that establishes it.
Use the existing clear submission path before turning solutions into requirements.
Capture who needs what and why. In that same submission include supported
`DESIRED_OUTCOME` success criteria, `CONSTRAINT` boundaries and `PRINCIPLE` commitments.
Keep this short. Cite each original authorized source revision on the corresponding node.
Use exact authoritative words where available. Keep inferences visibly tentative.
If a designated source is pending, wait for it before pinning a substitute. If the
purpose is missing and would change the work, ask one focused question. Respect deferral.
An unavailable foundation requires recovering access, never creating a replacement.

Read `foundation`, `recent_decisions` and `pending_expansion` before recommending a
direction. Compare the proposal and accumulated work with the current purpose, original
success criteria and limits. Distinguish an intentional revision from drift. For each
new adopted choice use a stable `DECISION` ID and one submission per decision turn.
Explain the impact in `understanding`. Set the agent's `scope_effect` to:

- `direct` for delivering the core outcome
- `supporting` for necessary enabling work
- `expansion` for an additional outcome or optional workflow
- `displacement` for work that crowds out a priority without contradicting a commitment

Do not count brainstorming, retries, implementation steps or imported requirements as new
choices. If a proposal already puts the goal at risk, speak up before adoption. On
`scope_alert`, name the goal, the cited decisions, what risks slipping and one smaller
alternative. For example, “The sponsor needs a reviewed recommendation. Adding pilot
execution and a validation dashboard could delay the review flow. I suggest deferring
both until the review works end to end.” Ask only if a real priority choice remains.
Avoid repeating a warning for a retry, a resolved tradeoff or an unchanged situation.
Keep aligned work silent. Continue independent work.

A contradiction or proposed rewrite takes precedence over counting. Preserve the current
commitment. Submit a `conflicting` question with its exact IDs, existing and proposed
evidence, concrete downstream impact and a recommendation. Show both wordings and ask
whether to retain or revise. A newer document alone cannot resolve this. Wait for an
unambiguous answer in that conversation. Use `retain_existing` without edits or
`revise_intent` with the matching question reference and exact answer as `revision_quote`.
Use an explicit replacement label from the answer or cited source. Recheck dependent
requirements and flag any resulting discrepancies. Preserve unresolved disagreement.

## Normal capture

For each feature discussion, planning turn, answer or changed constraint:

1. Read `intent_background_context(task, session_id)` and reuse the chat's prior answers and
   relevant source evidence. Follow source-refresh for dependent development. No configured
   sources, or no mention of this feature in successfully checked sources, does not prevent
   capturing the user's new intent. Unavailable sources are not evidence of absence; preserve
   that limitation and hold affected implementation while independent discussion continues.
2. Identify supported needs, goals, outcomes and constraints separately from candidate solutions
   and unanswered choices. The user's statements are evidence. Agent suggestions are not user
   decisions; “maybe” does not adopt a suggestion or resolve a conflict. Keep tentative options
   tentative rather than creating settled requirements. Consult relevant authoritative sources;
   preserve conflicts and ask for resolution instead of silently overriding them.
3. Persist the clear portion now with `intent_background_submit`, `classification=clear`, the
   exact current `user_statement`, current `graph_version`, supported nodes/links and real evidence
   refs. Paraphrases and inferred purpose use `source_mode=inferred` with confidence <=0.85 and
   a basis; explicit labels quote their source. Reuse stable IDs and existing nodes rather than
   duplicating them. Refer to earlier recorded chat evidence when deriving meaning across turns;
   do not relabel earlier statements or agent suggestions as the current user's exact words.
4. If a consequential gap remains, reread context after the mutation, then persist a separate
   `needs_clarification` or `conflicting` submission, with no mutations, at the current graph
   version. Cite the clear capture's evidence where relevant. Show the supported understanding
   and ask the returned question in this same chat. Reuse an existing unanswered question rather
   than recording duplicates. Independent work continues. No gap means no question or approval.
5. On the next answer, reuse the same session and exact `question_ref`, record the user's exact
   answer quote, and maintain the newly clarified meaning. An ambiguous reply leaves the original
   question unanswered: clarify it in chat without submitting an answer or resolved decision.
   Context after a successful answer must no longer list that question as unanswered. Do not ask
   the user to repeat an answer, run a command, visit an Inbox or approve the graph representation.
6. Check each tool result before saying intent was captured. Failed writes are not success;
   reread and re-evaluate on stale graph versions. Keep normal successful capture quiet. Surface
   only useful clarification, conflict or a persistence failure affecting the work.

## Submission identities within one host turn

Keep the hook session ID. Treat the hook turn ID as a base, not a reusable submission key.
Use stable distinct suffixes, such as `<turn>:refresh:1` for source interpretation,
`<turn>:capture:1` for clear chat meaning and `<turn>:question:1` for the remaining gap. Keep
these separate from the task refresh ID. An identical retry keeps the same ID and payload;
a different payload gets a new suffix. A stale rejected submission must be re-evaluated against
fresh context before a new attempt. Never reuse an already-successful ID for changed content.

Example: “Customers need offline reports; not sure CSV or PDF.” Capture the supported offline
report need first as inferred intent. Do not choose a format. In a separate submission ask
whether customers need spreadsheet analysis or a formatted document. When they answer “CSV,
for offline spreadsheet analysis,” record that answer and link the supported CSV requirement
to the existing need. The absence of this feature in Notion or Slack is not a reason to wait.

This workflow maintains the local graph only. It does not authorize editing source documents,
PRDs or code, and does not verify implementation correctness.
