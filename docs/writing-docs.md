# Writing the docs

This page is for anyone who writes or changes a doc, a skill, the README or AGENTS.md. After it, you know where a fact goes, how to word it and how the docs stay true while NexKit changes.

The docs say what NexKit is, how it behaves and why, for people who set it up, work with it or build it. Agents read the same docs.

## What goes where

Each kind of content has one home: write a fact there and link to it from everywhere else.

| Content | Home |
| --- | --- |
| What NexKit is, the quick start and where to read next | The [README](../README.md) |
| How to set NexKit up on a repository, what it needs and which versions it supports | [Set up a repository](setup.md) |
| Every command, in a comment and on your machine | [Commands](commands.md) |
| How NexKit behaves on a repository | [How it works](how-it-works.md) and the pages it links |
| Every setting, its default and what it does | The [configuration reference](configuration.md) and the pages it links |
| Why a run stopped or waits, and what to do | [Troubleshooting](troubleshooting.md), [When a person is needed](needs-a-person.md), [When a plan needs a person](needs-a-person-plans.md), [When a round of a pull request stops](needs-a-person-rounds.md) and [When autopilot waits](autopilot-waits.md) |
| The engine, its protocol and its hosts | [The engine](engine.md) and the pages it links |
| How NexKit is built | [Architecture](architecture.md) |
| What NexKit trusts, and how each untrusted input is contained | [Security](security.md) |
| A choice between real alternatives | A [decision](#decisions), listed in the [index](decisions.md) |
| How work on NexKit is done | [Delivery](delivery.md) |
| How NexKit is tested | [Testing](testing.md) |
| How an agent applies a rule, step by step | A skill that links the rule: `skills/`, or `.claude/skills/` for work on NexKit |
| Each feature and its status | The [roadmap](roadmap.md) |
| What a release changed, and how to upgrade | The [changelog](../CHANGELOG.md) |
| Who builds what, and its progress | GitHub issues and pull requests |
| Values the code owns: pins, defaults, limits | The code. A doc names the setting or constant; a test compares any list it repeats |

No doc says a thing "is built" or "is not built yet", except by the [planned marker](#planned-work). No doc holds dates, who asked for what, issue or pull request numbers, or how a rule used to read. The exceptions are links that track work: the roadmap's links to milestones, the issue a planned marker names, and the changelog.

## Style

Write for a reader who knows software and GitHub but not NexKit.

- **One reader, one job.** Each page serves one kind of reader doing one job, such as setting NexKit up or finding why a run stopped. Its first two sentences say who it is for and what they can do after it. Each `##` section opens by saying what it covers and why it matters. Two readers on one page make each skip the other's text.
- **The common path first.** A page gives the usual case first, as steps or a short table. Rare cases, reasons and alternatives follow, or live by link in the section or decision that owns them, so they do not bury the usual case.
- **Every sentence serves the reader's job.** No sentence restates another sentence or page, tells a rule's history, hedges or only announces what follows. A rewrite for style is its own change, with no word target. Text leaves a page only when its home keeps what it says or it is no longer true, because each sentence the reader skips costs time.
- **Built to be found.** A heading names the task or the thing it covers, such as "Turn on autopilot", never "Notes" or "Details". A lookup is a table of things with the same attributes, a numbered list is for steps, a bulleted list is for rules a reader scans, and prose is for an explanation. Use a bold lead-in only in a list of rules. A reader can stop after the section they need, because each section holds all of its own topic and reading on costs time.
- **Complete means one link away.** A reader does the page's job from the page alone and reaches every other fact by one link, so a page need not hold every case: one that did would be too long to use.
- **Write whole sentences.** Join related facts with "and", "because" or "so". A sentence that must be decoded is too short, and one that needs a second reading is too long.
- **A split names its subject.** A block or a sentence that a split starts names its subject, and never opens with a pronoun or a connector, such as "It", "This", "Otherwise" or "Only when they …", whose meaning sat in the text before the split. The split repeats the noun instead, because a reader may reach the second half on its own.
- **Use NexKit's words** as [how it works](how-it-works.md), its pages and [the engine](engine.md#words) define them. Name the role that acts: a person with write access, the owner, an agent, NexKit's App.
- **Show an example** when a rule is abstract: a configuration snippet, a command and its comment, the words a status shows.
- **Write in English,** like the code, the commits and the issues.

A page says what and why first, uses everyday words, gives an example before the rule, defines terms where they first appear, and links a decision at a section's end.

## Structure

The docs are split so that a reader or an agent reads only what a change needs, and pull requests rarely edit the same lines.

- **One kind of page.** A page is a reference page (how NexKit behaves), an explanation (why, and how the parts fit), a how-to guide (the steps of one task for one reader) or a tutorial. These are Diátaxis's kinds, and a page does not mix them.
- **One file for each topic, and one map.** [The map](README.md) opens with a reading path by what the reader wants. It then lists every file under `docs/` with what it holds and when to read it, and each skill of the plugin, grouped for people who use NexKit and people who work on it. A new file gets its row in the same change, and a test fails when a file has none. A new topic with more than a few sections starts in its own file. Decisions are listed through the [index](decisions.md), not the map.
- **Small files.** A doc under `docs/` holds at most 5,000 words, and a test checks it, so a reader or an agent reads only the page their job needs. A change that would take a doc past that splits it by topic: it moves whole `##` sections unchanged to a new file, gives that file its row in [the map](README.md), and links it from the page.

  No change rewords, merges or drops text to meet a word count, and a word count is never the reason to shorten a sentence. Text leaves a page only when its home keeps what it says or it is no longer true. The changelog sits outside `docs/` and has no limit.
- **Short agent instructions.** [AGENTS.md](../AGENTS.md) holds only where to look, the rules an agent must never break and the commands. A line belongs in it only when almost every session needs it, an agent would get it wrong without it, and it is a sentence linking the doc that holds its detail. It holds at most 800 words, and a rule at most 60. `.claude/CLAUDE.md` only imports it.
- **Short skills.** A skill holds one role's workflow steps and links the rules it applies. Its `description` says what it does, when to use it and when not to. `SKILL.md` routes to the workflow's parts, and a part few runs need is a file beside it. `SKILL.md` holds at most 1,000 words.
- **Stable links.** Link to a file, or to a heading in it, never to text that changes with status. Renaming a heading changes its anchor, so one change fixes every link to it. Every link in the docs, the README, AGENTS.md and the skills resolves, and a test checks it.

## Reference pages

A reference page says how NexKit behaves, as it is, and the agreed work not built yet. The reference pages are how it works, the configuration reference, troubleshooting, the engine and security, with the pages split from each.

- **Write the current rule, never the change.** When a rule changes, rewrite it where it lives and delete the old text. A page does not say "no longer", "now" or "this replaces". What changed between releases, and how to upgrade, is the [changelog](../CHANGELOG.md)'s and the configuration reference's *Upgrading from earlier releases*. Only those two, and the roadmap's *Done* section, may name an earlier major release or bound a rule by one.
- **One home for each rule.** Other pages link to it. A page may sum up another's rule in a linked sentence, but never restates its detail.
- **Give the reason** when a reader would ask why, in a sentence next to the rule. A longer argument is a decision, which the page links.
- **State a rule's scope by its kind.** Say what a rule covers by its kind, such as "every job that runs an agent", never by the files, jobs or settings that hold them today, so a new one falls under it without a change.
- **Leave values to the code.** Name the pin, the setting or the constant, not its value, unless a test compares the page with the code.
- **Describe NexKit for any repository.** The docs name no product or repository that uses NexKit, except the README's *Built with NexKit* list and the changelog.
- **Describe the engine for any host.** The engine's pages, protocol schemas and code use the engine's words and name no host, product or implementation it was built from. Each rule gives its own reason, and a host's page maps its platform onto those words. The reasons are in [D16](decisions/d16-the-engine-assumes-no-host-and-no-kind-of-change.md).

### Planned work

Agreed work that is not built yet carries the marker `_(planned, #<n>)_`, which names the open issue that builds it. The marker sits on a line of its own under the heading of a section planned as a whole, right after the bold lead-in of a single planned rule in a list, or in the row of a table whose rows are items. It never sits in the middle of a sentence. The pull request that builds the work removes it.

A page that describes a whole milestone's design ahead of it says under its title what is built so far and links the section that tracks the rest. That note goes when the milestone ends.

## References in the code

Comments in the code point at places that still hold, so a reader can find the rule and its reason.

- **A comment that says what the code must do links the doc section that states the rule,** as `docs/<page>.md#<section>`. The section holds the rule, so the comment stays true when it changes.
- **A comment that says why a choice was made cites the decision in force,** as `D<n>`.
- **The code, tests included, names no milestone, issue or pull request.** Progress and history move as work does. An example, such as a test's own issue `#5`, sits in a code span.

## Diagrams

A diagram shows what text says slowly: how parts fit, or how a flow runs. It follows the C4 model and is written in Mermaid inside the Markdown, so GitHub draws it and a review reads its diff.

- **Next to its text.** A diagram sits in the section it illustrates, and the text says the same in words, so a reader who cannot see it loses nothing.
- **One view.** A diagram shows one view at one level, such as the jobs of a run or the parts of a host. One that needs a legend, or more than about fifteen boxes, is split.
- **Names from the docs and the code,** so a reader can search for them.
- **No image files** under `docs/`.
- **True like any statement.** A change that makes a diagram wrong fixes it, as it fixes the text.

## Decisions

A decision records a choice that had real alternatives and is costly to undo: an architectural choice, a contract with the repositories that use NexKit, a security property or a way of working. A default value or a comment's wording is a rule in the page that owns it, not a decision. Each decision is linked from a rule or a page.

A decision is a file `decisions/d<n>-<slug>.md` with a row in the index, `decisions.md`, and it reads like this:

```markdown
# D<n>. <title that states the choice>

Status: **Proposed**

## Context

What forces the choice, in a few sentences.

## Decision

What was chosen, as a few rules. The detail lives in the pages that this links.

## Consequences

What becomes easier, what becomes harder, and what it costs.

## Alternatives

Each option not taken, and why. Optional.
```

A decision holds only the choice and its reasons, so it stays true while the pages around it change. It never holds progress, dates, names or issue numbers.

- **Proposed** is a working default that can still change and be edited freely.
- **Agreed** means the owner has accepted it and work may rely on it. A wording or a link may still be fixed, but any other change to the choice is a new decision: a narrower or wider scope, an exception added or removed, a case it now allows or forbids, or a new title. A wording fix leaves what the decision allows and forbids as it was. Only the owner sets **Agreed**, and a new decision stays **Proposed** until then.
- **A new decision that changes an agreed one replaces it whole.** It restates the parts that still hold, so the old file is never half valid. In the same change the old file is deleted, its index row says `Superseded by D<n>` with a link to its last text in git, and every page, link and comment that cited it follows the new decision. A number is never used again.

A change needs a decision when it makes a costly choice with real alternatives, or changes the choice of an Agreed decision. It adds a **Proposed** decision in the same pull request, linked from the rule or page that the choice shapes.

A change follows the decisions and rules in force, and none is widened to let it pass. When a review or check finds one forbids the change, the change follows it, or adds a **Proposed** decision that weighs the alternatives and goes ahead only once the owner agrees. A plan that would edit an Agreed decision's choice proposes such a decision instead.

A new decision takes the next number that no decision has used, superseded ones included. Its slug is its title in kebab-case, so the title must state the choice, as `D1. State lives only on GitHub` does. Its index row links the file and repeats the title without the `D<n>. ` prefix and the status:

```markdown
| [D1](decisions/d1-state-lives-only-on-github.md) | State lives only on GitHub | Agreed |
```

## How the docs stay correct

Docs drift when a rule sits beside its old text, progress enters the text, one fact lives in two places, built work still says planned, or a list misses an entry. These rules close each one.

1. **Every pull request states its docs.** The [review checklist](configuration.md#review-checklist) item that points at this page asks for them: the plan and the review name the doc sections the change touches, or say why it touches none. The pull request rewrites the section its change makes wrong, deletes what it replaces, removes the planned marker of what it builds, and searches the docs and the skills for each name it renames or removes, such as a setting, a command, a label or a status.

   It fixes any statement it makes false, and the review checks the docs diff against the code diff. A pull request that rewords or moves text a page already holds lists where each rule of the old text went, so the review compares the old and the new text rule by rule.

   The plan and the review also check the docs diff against [Style](#style): new text sits in its topic's home, says each rule once, gives the common path first and adds no sentence the reader's job does not need, and a change that adds to a page removes the text it makes unneeded.
2. **A setting, a command or a prompt contract changes together with its docs and skills,** in the same pull request, as its tests do.
3. **A changed decision is a new decision,** which replaces the old one as [Decisions](#decisions) says.
4. **Status lives in the roadmap and on GitHub.** The [roadmap](roadmap.md) records each feature and its status. The docs mark only planned work.
5. **The security page follows new trust boundaries.** A change that adds an untrusted kind of input, or a token, a secret or a job that holds one, updates the security page in the same change.
6. **A list of what the code defines has a test, or is not written.** A doc that lists what the code defines, such as settings, commands, statuses, labels or jobs, has a test that reads the list from both and compares them. Without such a test, the doc names the file that holds the list rather than copying it.
7. **A doc names a setting of this repository's `.nexkit/config.json`, never its value,** so the owner tunes it with a change to that file alone. The configuration reference's defaults are NexKit's own and are not such values.
8. **An audit reads the docs against the code every few merges.** An agent reads a share of the docs, the skills, the README and AGENTS.md each time, so every page is read every few audits. Its findings become issues that NexKit takes, of the kinds that the [docs audit skill](../.claude/skills/nexkit-docs-audit/SKILL.md) lists, such as a statement the code contradicts or planned work already built.

   It files every kind except `standard`: only the owner's own session reads a page against [Style](#style). It follows each row of the README's and the map's reading paths (the `route` kind). It also points each broken link of an open issue at its new home.
9. **Checks catch what a machine can.** `tests/test_docs.py` makes these checks, one test each, and compares this list with the file. A docs check is added only once the whole tree passes it: there are no lists of exceptions. Grouped by what they cover:
   - This list: `test_rule_9_lists_each_check_of_this_file_and_no_other`.
   - The map, links and skills: `test_the_map_lists_every_doc`, `test_the_map_names_each_skill_of_the_plugin`, `test_the_architecture_page_names_each_skill_of_the_plugin`, `test_the_links_of_the_docs_the_readme_agents_md_and_the_skills_resolve`, `test_each_link_to_how_it_works_and_its_pages_resolves`, `test_the_links_of_the_maintenance_skills_resolve`, `test_each_task_of_nexkit_maintain_links_a_delivery_section`, `test_each_skill_of_the_plugin_holds_at_most_1000_words`, `test_each_doc_under_docs_holds_at_most_5000_words`.
   - The security page and AGENTS.md: `test_each_test_the_page_names_exists_in_the_file_it_names`, `test_each_untrusted_input_names_a_rule_and_a_test`, `test_agents_md_holds_at_most_800_words`, `test_each_rule_holds_at_most_60_words`, `test_each_rule_links_a_doc_section`.
   - History, pins and the code's comments: `test_the_code_names_no_milestone_issue_or_pull_request`, `test_no_file_names_an_earlier_release_outside_the_history`, `test_the_supported_versions_table_gives_the_pins_of_the_code`, `test_every_runner_and_python_the_docs_and_skills_name_is_the_pin`, `test_the_release_list_names_each_file_that_holds_the_version`, `test_the_setup_page_installs_the_tag_of_the_version`, `test_no_doc_repeats_a_pinned_version`.
   - The README, its setup and commands pages, and the setup skill: `test_the_readme_holds_at_most_700_words`, `test_the_readme_sections_are_the_landing_page_s`, `test_each_description_of_nexkit_is_the_same`, `test_the_configuration_example_is_what_nexkit_init_writes`, `test_the_local_commands_table_lists_each_command_for_people_and_no_other`, `test_each_nexkit_option_the_readme_and_its_pages_name_exists`, `test_each_nexkit_option_the_setup_skill_names_exists`, `test_the_setup_skill_names_each_command_of_the_pipeline`, `test_the_setup_skill_s_priority_list_without_bug_is_the_default_in_the_code_s_order`, `test_the_commands_page_lists_each_command_the_code_accepts_and_no_other`.
   - The configuration reference: `test_the_permissions_table_lists_each_permission_the_app_asks_for_at_its_level`, `test_the_runtime_table_lists_each_runtime_the_code_defines_and_no_other`, `test_the_provider_table_lists_each_provider_the_code_defines_and_no_other`, `test_the_page_names_each_runtime_that_reports_usage_limits`, `test_the_key_tables_list_each_key_the_code_defines_and_no_other`, `test_the_stage_table_lists_each_stage_key_the_code_defines_and_no_other`, `test_the_cache_field_list_names_each_cache_key_the_code_defines_and_no_other`, `test_the_renamed_table_lists_each_key_the_code_renames_and_no_other`, `test_the_pages_list_each_secret_an_older_workflow_can_pass_and_no_other`, `test_each_key_row_gives_the_code_default_and_range`, `test_the_complete_configuration_lists_each_key_the_code_defines_and_no_other`, `test_the_complete_configuration_holds_each_default_it_says_it_does`, `test_the_workflow_file_table_lists_each_trigger_of_the_template`, `test_the_app_upgrade_lists_each_workflow_permission_of_the_template`.
   - The checks and autopilot pages: `test_the_page_lists_each_refusal_of_the_code_and_no_other`, `test_the_code_refuses_each_listed_pattern`, `test_the_field_list_names_each_check_key_the_code_defines_and_no_other`, `test_the_page_names_the_limits_of_check_heads`, `test_the_page_lists_each_step_file_the_code_drops_and_no_other`, `test_the_settings_block_lists_each_autopilot_key_the_code_defines_and_no_other`, `test_the_settings_block_holds_each_default_but_enabled`, `test_the_page_lists_each_default_priority_label_in_the_code_s_order_and_no_other`.
   - Architecture and how it works: `test_the_page_has_a_section_for_each_part`, `test_each_job_has_a_row_with_its_tokens_and_secrets`, `test_each_module_has_a_row`, `test_each_folder_row_names_each_module_of_its_folder_and_no_other`, `test_the_engine_row_names_each_module_of_the_engine_and_no_other`, `test_the_script_table_lists_each_file_of_scripts_and_no_other`, `test_the_job_diagram_shows_each_job_of_the_pipeline_and_the_order_it_waits_in`, `test_the_run_table_has_a_row_for_each_job_of_the_pipeline`, `test_the_run_table_gives_the_commands_that_run_each_job`, `test_the_maintain_row_lists_each_task_of_maintain_and_no_other`, `test_the_outcome_table_lists_each_outcome_the_code_defines_and_no_other`, `test_an_uncounted_outcome_never_says_it_counts_against_a_round_limit`, `test_the_state_page_lists_each_artifact_that_holds_state_and_no_other`, `test_the_state_page_lists_each_marker_the_code_defines_and_no_other`, `test_the_page_lists_each_run_status_the_code_defines_and_no_other`, `test_the_marker_table_lists_each_field_a_run_marker_holds_and_no_other`, `test_the_artifact_table_lists_what_report_downloads_for_each_command`.
   - Decisions, labels and the review checklist: `test_each_decision_file_follows_the_template`, `test_the_index_has_one_row_for_each_decision_file`, `test_each_decision_is_linked_from_a_rule_or_a_page`, `test_the_label_table_lists_each_label_the_code_creates_and_no_other`, `test_each_checklist_item_names_one_doc_and_asks_for_each_of_its_rules`.
   - Stages and reviews: `test_the_plan_layout_lists_the_sections_the_code_writes`, `test_the_review_layout_lists_the_parts_the_code_writes`, `test_the_resolution_table_lists_each_mark_the_code_writes_and_no_other`, `test_the_review_layout_gives_each_mark_the_code_writes_and_no_other`.
   - Redaction, agents and failure handling: `test_the_page_lists_the_secret_words_and_names_the_code_has`, `test_the_page_lists_each_token_shape_the_code_redacts_and_no_other`, `test_the_code_redacts_each_listed_shape_and_each_pattern_has_one`, `test_each_page_lists_the_words_of_failure_line_and_no_other`, `test_the_page_lists_what_a_failure_signature_removes_and_no_other`, `test_the_failure_table_lists_the_retry_delays_the_code_has`, `test_the_failure_table_counts_the_tries_the_code_makes`, `test_the_access_table_lists_the_read_only_tools_and_no_other`, `test_the_page_lists_each_optional_result_field_and_no_other`, `test_the_page_lists_each_reason_a_link_is_not_read_and_no_other`, `test_the_page_lists_each_key_the_runtime_schema_drops_and_no_other`.
   - Mentions and repeated values: `test_the_mention_table_lists_each_outcome_that_needs_a_person_and_no_other`, `test_each_row_says_what_the_code_writes_in_the_mention`, `test_the_engine_refusal_section_quotes_the_step_of_each_cause_with_and_without_a_pull`, `test_the_waits_page_quotes_the_steps_of_a_continued_run_that_did_not_start`, `test_each_value_a_page_repeats_is_its_constant`.
   - The status skill and autopilot: `test_the_page_lists_the_check_jobs_and_no_other`, `test_the_skill_lists_each_issue_state_the_code_sets_and_no_other`, `test_the_skill_lists_each_autopilot_state_the_code_gives_and_no_other`, `test_the_skill_lists_each_pull_request_state_the_code_gives_and_no_other`, `test_the_skill_lists_each_key_status_returns_and_no_other`, `test_the_page_lists_each_outcome_an_approval_merges_after_and_no_other`, `test_the_event_table_lists_the_settings_that_gate_each_task_and_no_other`, `test_the_page_lists_each_mergeable_state_the_code_accepts_and_no_other`, `test_the_page_lists_each_rule_that_blocks_every_merge_and_no_other`, `test_the_title_table_lists_each_title_the_code_writes_and_no_other`.
   - Testing and the engine: `test_the_page_names_each_invariant_of_the_walker_and_no_other`, `test_the_page_lists_each_action_that_carries_an_item_on_and_no_other`, `test_the_page_lists_each_reason_code_of_the_step_answer_and_no_other`, `test_the_page_lists_each_update_withheld_code_in_the_code_s_order_and_no_other`, `test_the_page_lists_each_path_that_starts_the_smoke_test_and_no_other`.
   - How the text reads, outside front matter, code blocks and tables of each file the docs audit reads:
     - `test_each_page_opens_with_a_short_paragraph`: the block after the `# ` title is a paragraph of at most 60 words, since its first sentences say who the page is for and what they can do after it (*One reader, one job*).
     - `test_no_heading_is_only_a_vague_word`: no heading is only "Notes", "Details", "Overview", "Other", "Misc" or "General", since a heading names the task or thing it covers (*Built to be found*).
     - `test_no_paragraph_is_too_long`: each paragraph and list item holds at most 100 words, since a wall of text hides the step a reader came for (*Built to be found*).
     - `test_no_passage_is_in_two_files`: no paragraph or list item shares a run of at least 15 words, compared in lower case, with one in another file, since a rule is said once, in its home, and other pages link it (*Every sentence serves the reader's job*).
