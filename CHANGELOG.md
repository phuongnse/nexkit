# Changelog

## 7.5.0

Fixes for runs that GitHub's API rate limit, a lost dispatch or a report run again left waiting for
a person, found while NexKit 7.4.0 ran on its own repository. Sweeps spend fewer API calls, budgets
count only rounds that ran, and a plan can name the issues it waits for. The engine names the reason
of each refusal and each wait for a person, and replies word it. The protocol is 1.10, and the state
document's schema version is 8, which a pin moved back to an earlier release refuses. NexKit's
releases now ship first as prereleases.

- A `report` that GitHub stops at any of its calls, and that `report-wait` runs again in the same
  run, ends as one that nothing stopped (#1686, #1726, #1687, #1725, #1688, #1731, #1722, #1741,
  #1737, #1750). It carries out the stage stop that its first try stored, ends merged after a merge
  that went through, posts the round's review once and starts an automatic fix round once. Before,
  such a report could end with the step to report a NexKit issue, as after
  `The item has no pending runAgent to answer.`, or post a review or start a round twice. A GitHub
  error while an item's stored state is read reaches its caller instead of reading as no state
  (#1735, #1747). A report that the rate limit stopped after the engine stored the round's checks
  and review finishes the round from them on its second try, and merges an approved pull request
  (#1678, #1682). See [Failure handling](docs/failure-handling.md#failure-handling).
- A `report` that GitHub's API rate limit stops beyond its in-job wait pauses on a `githubLimit`
  wait that the engine stores, and its round starts again after the reset (#1708, #1721, #1711,
  #1727). Every limit wait is shown from one table, so a round resumed after the rate limit no
  longer names the usage limit (#1709, #1724). While `report` waits in its job, the round's comment
  shows the ⏸️ line (#1712, #1782). A report whose try after the reset fails another way is paused
  and started again by the sweep, and a paused fix round starts again as a review of its pushed
  commit (#1723, #1742). A writer's command that the rate limit stops in `route` gets no reply and
  no failed job: it waits for a reset at most 45 minutes away in the same run, and pauses until a
  later or unknown reset, then starts again (#1783, #1839, #1784, #1846). A command that the rate
  limit stops while NexKit reads the item's state is no longer told to report a NexKit issue
  (#1677, #1679). See
  [Resuming after the reset](docs/usage-limits.md#resuming-after-the-reset).
- An approval, a confirmation of criteria or a plan edit that a GitHub error stops in `route` is
  no longer dropped. A rate limit, a server error or a failed connection shows a waiting line where
  the person acted and carries the action out once more in the same job, and any other error, or a
  second stop, replies there with the error and the step to approve again (#1849, #1855, #1850,
  #1876). See [Failure handling](docs/failure-handling.md#failure-handling).
- A rate limit, a server error or a dropped connection while NexKit reads the issues above a part
  of a split no longer refuses the part's merge. A round's report runs again after its wait and
  merges (#1802, #1809), and a merge that a sweep or an approval tries again waits as
  `split_waiting` for the next sweep (#1803, #1810). See
  [Automatic merge](docs/merges-and-waits.md#automatic-merge).
- A sweep, `step` run or waiting run that GitHub never starts is sent once more by the job that sent
  it, within about 3 minutes, instead of waiting for a later sweep or the hourly run (#1748,
  #1752). A sweep or waiting run lost twice fails its job with an error that names a GitHub Actions
  outage. A sweep's `step` run lost twice makes its issue wait for a person with the reason
  `outage`, and `notify` is mentioned once (#1749, #1857). Every dispatch goes through one sender
  (#1728, #1746). Autopilot's command starts and resumed commands store their record before they
  dispatch, so a sweep starts again one whose dispatch failed (#1913, #1925). See
  [Replaced sweeps and lost steps](docs/work-without-a-command.md#replaced-sweeps-and-lost-steps).
- A sweep saves what it read, with each answer's ETag, as the `nexkit-sweep-reads` artifact, and
  the next sweep loads it after a check of where it came from, so an item that did not change costs
  no charged call (#1794, #1801, #1795, #1808, #1796, #1835). Each job's log lists its charged calls
  by kind of request (#1792, #1799). See
  [What a sweep reads and what it costs](docs/autopilot.md#what-a-sweep-reads-and-what-it-costs).
- An automatic fix round counts toward `fix.max_auto_rounds` only when it ends after running, and a
  conflict round toward `conflicts.max_rounds` only when its agent gives a result (#1745, #1790,
  #1733, #1807). A round that GitHub never ran, that stopped on transient errors after its last
  wait, or that stopped at a usage limit with no reset gives its count back (#1743, #1753), and so
  does an automatic fix round that found its change already merges cleanly (#1646, #1651). The
  host keeps no count of its own, not even of conflict rounds and branch updates, and
  `auto_fixes` leaves the pull request's state comment, which an older comment loses without error
  (#1664, #1675, #1663, #1676, #1744, #1760). A pull request whose conflict rounds are used up gets
  no automatic conflict round and no mention with a wrong step (#1639, #1641). See
  [Failure handling](docs/failure-handling.md#failure-handling).
- A writer's comment or edit that arrives while a round's report runs starts the fix round that
  carries it on, and nobody is asked to approve first (#1683, #1717). A writer's `/nexkit review`
  after a person's push is no longer lost (#1703, #1740). A move of the base branch stops a round in
  its review, as it stopped one in its checks, and the next round starts at once (#1813, #1820). A
  pull request that waits for the default branch's failure is checked and reviewed again when the
  wait ends, and counts no fix round (#1817, #1822). Its round's comment is one short line that
  names the failing checks and the `nexkit:ci` issue, says there is nothing to do, and mentions
  nobody (#1818, #1851). See
  [When the base branch moves](docs/base-branch.md#failing-checks-the-default-branch-has).
- A plan can name open issues that must close first. Autopilot marks the issue, or each part of a
  split, *blocked by* them and starts nothing until they close (#1805, #1821, #1804, #1811). A
  blocked `/nexkit go` can say which answer waits for an open issue, and that answer holds the round
  until the issue closes (#1806, #1824). A plan that stops as blocked, on an error or at its time
  limit leaves the issue waiting for a person, autopilot no longer plans again by itself after a
  plan error, and a writer's second `/nexkit plan` starts at once (#1763, #1791). See
  [Answers and splits](docs/work-without-a-command.md#answers-and-splits).
- The engine names why it refuses a request, starts no conflict round or starts no branch update,
  and why an item waits for a person, such as a change of requirements that no round carries or a
  close that GitHub refused (#1671, #1714, #1695, #1715, #1696, #1830, #1832, #1836). A change of
  requirements that no round carries asks for `/nexkit fix`, not an approval, and an approval
  then gets one reply that says why (#1642, #1650). A plan's wait
  for a person comes from the step that stores its result (#1697, #1706). `nexkit status` lists
  *Needs a person* from the stored state alone, worded by one table (#1698, #1710). Protocol 1.10
  adds `reason`, `waitFor` and `updateWithheld` to the `step` answer, `cause` to `needPerson`,
  `refused` to a close's result, `limit.for` to `actionLost`, and `prerequisites` and `waits_for`
  to the plan and implement results. The reply to a refused command, and the log line of a refused
  conflict round, are worded from the engine's reason alone and read no stored state (#1672, #1856,
  #1673, #1858). See [Local commands](docs/commands.md#local-commands).
- Every finished run of a watched workflow on the default branch requests a sweep, passed or
  failed, so an issue that the docs audit opens is planned after its run, not at the next hourly
  schedule (#1905, #1919). See [When a finished run is noticed](docs/autopilot.md#when-a-finished-run-is-noticed).
- A CI failure on a commit from before the fix that closed its `nexkit:ci` issue goes to that
  closed issue and opens no new one (#1640, #1643). An issue's title shows an annotation's whole
  path, and more than five new flaky tests in one run open one issue (#1644, #1652). See
  [CI on the default branch](docs/ci-on-the-default-branch.md#ci-on-the-default-branch).
- A review comment numbers its criteria and checklist items, names an unmet item by its number,
  and shows every finding as prose, never collapsing a blocking one (#1637, #1638). See
  [Review](docs/stages.md#review).
- `nexkit doctor` and `nexkit status` say when GitHub or a person disabled `nexkit.yml`, and when
  no scheduled run came for three schedule intervals, since the waits that only the schedule ends
  never end then (#1906, #1918). See
  [No scheduled run of nexkit.yml since](docs/troubleshooting.md#no-scheduled-run-of-nexkityml-since).
- `nexkit doctor` asks to remove a `pull_request_target` trigger from the caller workflow, such as
  the one that the 7.5.0 prereleases asked for. GitHub refuses that trigger on public repositories
  unless an Actions policy allows it, so its runs never start (#1903, #1912). See
  [Stopping a round in its checks or review](docs/events-that-start-work.md#stopping-a-round-in-its-checks-or-review).
- Each release ships first as the prerelease `vX.Y.Z-rc.N`, and the release is published on the
  same commit once the sandbox's scenarios passed on the prerelease (#1837, #1838, #1893, #1895).
  `nexkit status` and `nexkit doctor` fetch a pinned prerelease as a release. See
  [Which release a local command runs](docs/commands.md#which-release-a-local-command-runs).

<!-- Left out: #1691, #1692, cc1093e, #1720, #1751, #1693, #1759, #1781, #1786, #1800, #1812, #1828,
#1825, #1842, #1843, #1845, #1847, #1848, #1852, #1854, #1880, #1881, #1882, #1883, #1885, #1884,
#1887, #1890, #1889, #1891, #1892, #1897, #1898, #1899, #1901, #1902, #1814, #1823, #1815,
#1853, #1633, #1636, #1653, #1654, #1655, #1656, #1660, #1680, #1674, #1694 -->

## 7.4.0

Fixes and one improvement for runs that stop at a usage limit, a time-out or GitHub's API rate
limit, found while NexKit 7.3.2 ran on other repositories. Protocol 1.9 adds the time limit of a
check that timed out.

- A writer's `/nexkit review` or `/nexkit fix` on a pull request whose review is paused, at a
  usage limit or after a transient error, ends the pause and starts that round at once (#1618,
  #1620). Before, the engine refused it while the item was `reviewing`, though the docs promised
  it, as they did for plan and fix pauses. See
  [What the comment shows](docs/usage-limits.md#what-the-comment-shows).
- A review that runs again after a usage limit or a transient stop runs its checks again, and the
  engine decides the round on them, not on the checks of the paused round (#1621, #1624). Before,
  a resumed review whose checks now passed and whose review approved still started a fix round
  for the paused round's failure, which found nothing to fix and waited for a person. See
  [Resuming after the reset](docs/usage-limits.md#resuming-after-the-reset).
- A check that NexKit stopped at its time limit records `timed out after N minutes` as its
  failure, and the fix prompt, the review prompt and the round's comment say so, with the limit
  (#1622, #1623). A line that only counts zero failures, such as MSBuild's `0 Error(s)`, is no
  longer a failure line. Before, a time-out took a line of its output as its cause, and a fix
  round looked for a build error that did not exist. The prompt's check result carries
  `timedOutMinutes` (protocol 1.9). See [Diagnosis rounds](docs/failure-handling.md#diagnosis-rounds).
- A usage limit whose reset is further away than `usage_limit.wait_minutes` is waited for by a
  chain of `resume` runs, each started by the one before, until no paused command is left (#1619,
  #1626). Before, such a command waited for an hourly `schedule` run, which GitHub may delay by
  hours or never start. Each `resume` run holds a runner while it waits, which private
  repositories pay for; `usage_limit.wait_minutes: 0` keeps the schedule alone. See
  [Resuming after the reset](docs/usage-limits.md#resuming-after-the-reset).
- A `report` that GitHub's API rate limit stopped waits in its job for the reset, when the reset
  is known and at most 65 minutes away, then mints a new App token and finishes the round with
  the results it already has (#1627, #1629, #1630). The wait holds no token and makes no API
  call, and the job's time limit is now 95 minutes. Before, the round's results were lost, its
  comment kept showing it as running, and a later sweep ran the whole command again. A limit
  with no known reset, or one further away, works as before. See
  [Failure handling](docs/failure-handling.md#failure-handling).

## 7.3.2

Two fixes for autopilot's issues that waited for a person they did not need, found while NexKit
7.3.1 ran on other repositories. Both stuck states date from 7.0.0.

- A run whose stored state already holds a wait for a time or a usage limit starts its command
  again when that wait ends, even when its report was lost (#1611, #1614). Before, a plan run whose
  `report` GitHub's API rate limit stopped left a `time` wait with no counted loss, and the
  lost-run step ended in an error that asked a person to report a NexKit issue. An issue already
  stuck this way starts its command again at the next sweep after the wait's time. See
  [Runs that never end](docs/work-without-a-command.md#runs-that-never-end).
- An issue whose blockers closed after its state was stored starts its first plan (#1612, #1613).
  GitHub gives an issue no event when its blocker closes, so a part of a split stored while its
  blockers were open kept waiting for them, and the first plan ended in an error that asked a
  person to report a NexKit issue. The first plan now sends the close of each stored blocker that
  no longer blocks the issue before its start, and an issue already stuck this way plans at the
  next sweep. See [Store a decision](docs/github-host.md#store-a-decision).

## 7.3.1

A fix for the merge of a split's parts, found while NexKit 7.3.0 ran on other repositories.

- A closed issue above a part of a split no longer holds the part's merge (#1606, #1607). Before,
  the walk up the part's lineage stopped at an issue with a writer's comment after its plan even
  when that issue was closed, so a ready pull request waited as `split_waiting` for a re-plan that
  autopilot never starts. The walk now ends at the first closed issue, and a pull request already
  waiting this way merges on the next sweep, with no new round. `nexkit status` names the open
  issue above whose re-plan a split wait waits for, and no longer prints `waits for #None`. See
  [Automatic merge](docs/merges-and-waits.md#automatic-merge).

## 7.3.0

NexKit follows a writer's changes to an issue, to its plan and to their own comments. Before
`/nexkit go` it plans the issue again. On an open pull request, one fix round carries the change on.
An issue that autopilot split has its parts revised. The plan's acceptance criteria show what the
review verified, and a writer's tick confirms the rest, which can merge the pull request: see
*Upgrade*. Every run comment says why the run started. NexKit shows the text it quotes whole, and
every step it gives a person was followed in a test. The protocol is 1.8.

- A tick in a checkbox of a NexKit comment no longer voids the comment, so its markers still count
  and autopilot goes on. Any other edit still voids it (#1368, #1372, D19, proposed). A writer's
  `/nexkit plan` or `/nexkit go` carries an item on past a NexKit comment that someone else
  changed (#1369, #1377).
- After each review, the App ticks the plan's acceptance criteria that the review verified, and
  clears the others (#1455, #1465). A writer's tick of a criterion that the review could not verify
  stays ticked on the current head (#1467, #1470). Once a writer has confirmed each of those
  criteria, a `ready` pull request merges under `merge.auto`, as an approved one does. This applies
  only when it has no checklist item for a person (#1457, #1468, #1473). See
  [Merging after a writer's tick](docs/work-without-a-command.md#merging-after-a-writers-tick).
  A host whose agents cannot write tests sends what its review can see, and its plans then ask for
  criteria the review can verify there and its implement rounds for no test (#1597, #1598).
- With autopilot, a writer's change after the plan plans the issue again, as a comment does. The
  change can be an edit of the issue's title or text (#1456, #1475), of the plan comment beyond its
  checkboxes (#1460, #1479), or of their own comment (#1458, #1477). The re-plan's prompt lists each
  change under *Since the last plan*, with a line diff for an edited comment, and NexKit adds 👀 to
  each comment it takes as a change. A `/nexkit go` whose run has not begun is replaced by the plan
  (#1462, #1466). A change made while a plan or implement round runs starts one plan when the round
  ends or its hold is released (#1463, #1472, #1464, #1474).
- With autopilot and an open pull request, one fix round carries the change on. That change can be
  a writer's edit of the issue, of the plan comment or of their own comment, or a plain comment on
  the issue or the pull request. The round revises the plan's acceptance criteria, names the writer
  and counts toward no `fix.max_auto_rounds` (#1508, #1521, #1509, #1522, #1524, #1529, #1527,
  #1535). The pull request does not merge until a round has carried the change on (#1525, #1534).
  After the merge or the close, the writer gets one reply that the change was not carried on
  (#1514, #1523). Without autopilot, NexKit's comments name the change and the command that carries
  it (#1461, #1478, #1526, #1533). Each change is carried by one round, the round whose prompt shows
  it (#1564, #1570). See [Change a plan](docs/change-a-plan.md#change-a-plan).
- Writers' plain comments that ask for no change, such as a question, first get a short change
  check: one session with no tools, on triage's agent. When it finds no change, no plan or fix agent
  runs and no round counts (#1550, #1553, #1551, #1554, #1552, #1555). No schema that NexKit hands
  an agent runtime carries the keys that only describe it, so the check runs on Claude Code, and the
  smoke test runs it (#1563, #1566, #1569, #1567, #1585). A fix round whose agent finds that the
  comments it carries ask for no change ends as `no_change_asked` too (#1565, #1568). One whose
  agent finds that the branch already does what the change asks carries the change: it revises the
  criteria and reviews the same head again (#1594, #1595). A round that changed nothing and whose
  merge conflicts with the base branch starts the conflict round (#1596, #1599). See [The
  change check](docs/agents-and-profiles.md#the-change-check).
- With autopilot, a writer's change to an issue that autopilot split plans it again and revises
  the split. It files the new parts. A part that the new plan rewrites is planned again, or gets a
  fix round on its open pull request, down to the lowest level. Dropped parts with no work under way
  close. A dropped part with an open pull request waits for a person. A split made by hand is never
  revised (#1511, #1528, #1530, #1532, #1536, #1540, #1537, #1541, #1538, #1542, #1539, #1543,
  #1515, #1544, #1545, #1547, #1546, #1548, #1556, #1559, #1557, #1561). No part merges while an
  issue above it is being planned again: its round ends as `split_waiting`, and a sweep merges it
  later (#1558, #1560). See [Parts of a split](docs/autopilot.md#parts-of-a-split).
- The limits on parts are settings: `autopilot.max_parts` (10) and `autopilot.max_depth` (3)
  (#1373, #1391). See [Limits on parts](docs/work-without-a-command.md#limits-on-parts).
- Plan, implement and fix prompts say that autopilot's answers in the discussion are the owner's,
  by the owner's own setting, so an agent follows them as a person's and does not ask again. A
  person's comment that copies the autopilot heading is shown quoted (#1600, #1601).
- Every run comment has a **Why:** line that says why the run started. It names the person and
  their command, autopilot's reason or the kind of automatic round (#1364, #1371, #1431, #1438).
- NexKit shows what it quotes whole. A plan, a review or a run report too long for one comment
  goes on in more comments instead of being cut or lost (#1378, #1393, #1379, #1398, #1380, #1405).
  Reasons, errors, findings, criteria, questions and options are shown whole and inert, in a
  collapsed block when long (#1381, #1396, #1382, #1422, #1430, #1435). CI bug and Dependabot
  issues show test names, messages and log lines whole and link the whole log (#1385, #1425).
  Titles and statuses that GitHub limits say where the whole text is (#1383, #1423).
  `nexkit status` wraps long titles (#1384, #1424).
- Each reply, wait and mention that asks a person to act names a step that ends it. A test sets up
  each cause on a fake GitHub and follows the step. The steps that proved wrong are reworded: engine
  refusals, chosen by cause (#1387, #1397); autopilot's waits (#1399, #1406, #1400, #1407, #1401,
  #1409, #1402, #1421); run outcomes and `nexkit status` reasons (#1403, #1408, #1404, #1445);
  refused merges and merge waits (#1446, #1450, #1447, #1451, #1448, #1452); and command refusals on
  a pull request (#1449, #1453). `/nexkit split` reads issue numbers only from its command's line
  (#1374, #1426).
- Rounds:
  - A fix round whose `setup` fails on a head behind its base updates the branch and runs again once
    (#1480, #1485, #1481, #1497).
  - A `setup` failure that repeats the same error asks for a person instead of waiting to run again
    (#1469, #1471), and its retry line says NexKit counts it as transient (#1482, #1484).
  - A conflict round that finds nothing to merge counts against no budget (#1441, #1444).
  - A later round marks an earlier round whose report was lost as lost (#1442, #1443).
  - An open review finding stays until a later review resolves it, and a person's `/nexkit fix`
    shows the fix agent every open finding (#1483, #1496).
- The pipeline installs claude-code 2.1.332 (#1357).
- The protocol is 1.8, with optional fields that an older host neither sends nor needs. They are:
  - `startAgain` on `actionLost` (1.4, #1358, #1365);
  - `setup` on the result of `runAgent` (1.5);
  - for revised splits, the `reviseSplits` policy, `change` and `drop` in `createParts` and `kept`
    in its result, `part` and `changed` in a plan, the `split` and `criteria` prompt inputs, and the
    fix result's `acceptance_criteria` (1.6);
  - `noChangeAsked` on the result of `runAgent`, and `no_change_asked` and `already_done` in the fix
    result (1.7);
  - `reviewSees` in the prompt call's `workspace`, for a host whose agents cannot write tests (1.8).

  The engine's state document is at schema version 4. The engine and the GitHub host step stored
  documents of versions 1 to 3 up to it. See [Versions](docs/engine.md#versions).
- Pages that did not match the code now do. These are the README's protocol version, the Dependabot
  advisory labels, the prompt call's inputs, D16 and the engine's own words, the check artifacts'
  names, the settings of each automatic task, and the order in which the engine shortens texts.
  Tests keep those lists equal to the code (#1571, #1584, #1492, #1504, #1494, #1506, #1495, #1507,
  #1493, #1505, #1486, #1498, #1418, #1437, #1419, #1439, #1488, #1500, #1489, #1501, #1414, #1432,
  #1415, #1433, #1416, #1434, #1417, #1436, #1487, #1499, #1490, #1502, #1491, #1503). The docs
  audit also corrected the pages on autopilot's waits, CI issue titles, engine hosts, the GitHub
  host's words, the engine, runs that need a person, security and testing, and its own skill
  (#1573, #1586, #1574, #1587, #1575, #1588, #1577, #1589, #1576, #1590, #1578, #1591, #1579, #1592,
  #1580, #1593, #1572, #1582).

### Upgrade

- With `merge.auto` on, take the `issue_comment` trigger (`types: [created, edited]`), the `item`
  job's `if:` and the `nexkit` job's concurrency group from the workflow that `nexkit init` writes.
  With them, a writer's tick of the criteria that the review could not verify can merge the pull
  request. `nexkit doctor` reports a workflow without them. Without them, NexKit works as before,
  and a tick merges nothing.

## 7.2.0

NexKit copes with GitHub's API rate limit, which an App's installation shares between every
repository it serves: it spends fewer calls, pauses a run that the limit stopped and starts it again
after the reset, and starts no automatic work while few calls are left. An agent run that never
started no longer leaves an item stuck. NexKit's launchers leave the plugin's `bin/` folder, so a
caller's `item` job now uses NexKit's action: see *Upgrade*. The protocol is 1.3.

- GitHub reads send each answer's ETag back with `If-None-Match` for the life of one command, and
  an unchanged answer, a `304`, costs no call (#1327). Each pipeline command ends its log with the
  calls it spent and what the installation has left.
- A rate-limit error carries the limit's reset. A call whose limit resets within two minutes waits
  for it and tries once more, and one with a farther reset fails at once, instead of short tries
  that cannot pass (#1331).
- When a rate limit stops a run's `report` job, the job leaves the reset in the artifact
  `nexkit-rate-limit` (#1333). A sweep then pauses the run instead of counting it as lost: its
  comment shows ⏸️, and the same command starts again after the reset, with no lost try, no budget
  and no mention (#1334). One command waits this way at most twice in a row within six hours. See
  [Failure handling](docs/failure-handling.md#failure-handling).
- A sweep reads the App's calls left before it starts a command, and with too few it starts
  nothing, so no round spends agent time that it then cannot publish or report (#1329). Each issue
  waits for the reset without a person, and a sweep runs again soon after the reset, not at the
  next hourly schedule, which GitHub often runs late (#1343). See
  [Calls left of GitHub's API](docs/autopilot.md#calls-left-of-githubs-api).
- When only the report of an automatic `/nexkit go` was lost after its pull request opened,
  autopilot starts `/nexkit review` on that pull request (#1326). Before, it started `/nexkit go`
  again, which was refused, and the issue waited for a person.
- An agent run that the item's state holds but no run carries out no longer keeps the item
  waiting (#1297, #1298). A sweep lets it go after `autopilot.lost_after_minutes`: when the last
  review passed the head, the item goes back to `ready`, and otherwise a person is asked once. See
  [A stored agent run that never started](docs/work-without-a-command.md#a-stored-agent-run-that-never-started).
- A writer's command that the engine starts nothing for on a NexKit pull request gets a reply that
  names the pending run, and never points to `/nexkit plan` or `/nexkit go` (#1315). A run that
  starts a writer's earlier command no longer also posts the engine's refusal of the same command
  (#1316), and `route` no longer fails when a run's own command asks for the stage an earlier one
  starts (#1323, #1324).
- A plan whose change needs a protected path, and other files that can merge first, splits the
  protected change into its own part (#1344). The other parts go on by themselves, and only that
  part waits for a person to make it by hand. Before, the whole issue waited.
- `cli/nexkit` and `cli/nexkit-engine` replace `bin/nexkit` and `bin/nexkit-engine`, since
  claude.ai refuses a plugin with files in its `bin/` folder (#1349, #1350). A caller's `item` job runs
  NexKit's new action, `uses: phuongnse/nexkit/item@<tag>`, and checks NexKit out no more, so it
  names no path inside NexKit. `nexkit doctor` reports an `item` job that does not use the item
  action. `nexkit status` and `doctor` run only a pinned release from 7.2.0, so with an older pin
  they stop and name `--own-release` (#1353, #1354). The engine's image runs
  `/opt/nexkit/cli/nexkit-engine`, with the same entrypoint.
- The plugin has its icon (#1346, #1348).
- The protocol is 1.3, with two optional fields: `notRun` in the result of `runAgent`, for a run
  the host found never started (1.2), and `limit` in `actionLost`, for agent work or checks that a
  limit stopped (1.3) (#1297, #1332). A host of 1.1 sends neither and sees no change. See
  [Versions](docs/engine.md#versions).
- Pages that said what the code does not do now match it: who reviews a change and what `actors`
  decides (docs/engine-hosts.md), which token reads a comment's edit history (docs/security.md),
  a ruleset that leaves squash out (docs/merges-and-waits.md), when autopilot plans again (D15),
  and the optional result fields (docs/agents-and-profiles.md) (#1301, #1302, #1306, #1307, #1308,
  #1309).

### Upgrade

- In `.github/workflows/nexkit.yml`, replace the steps of the `item` job with one step,
  `- id: item` and `uses: phuongnse/nexkit/item@v7.2.0`, as `nexkit init` writes it. The job's
  checkout of NexKit and its Python go. `nexkit doctor` reports an `item` job that does not use
  the item action. Until the pin moves, `nexkit status` and `doctor` of 7.2.0 run only with
  `--own-release`.
- A script or skill of your own that runs `bin/nexkit` or `bin/nexkit-engine` from a clone of
  NexKit runs `cli/nexkit` or `cli/nexkit-engine`.

## 7.1.1

Fixes for conflict rounds, found while NexKit 7.1.0 ran on other repositories.

- An automatic conflict round pushes git's clean merge of the base branch when GitHub still
  reports the pull request as conflicting (#1291). Git follows renames and GitHub's mergeability
  check does not, so when both sides move one file to the same new path, git merges cleanly while
  GitHub sees a conflict. Before, every round ended with nothing to do and the pull request could
  not merge until a person pushed the merge. When GitHub reports the pull request as mergeable, a
  clean round still pushes nothing. See [Which view decides](docs/base-branch.md#which-view-decides).
- A second conflict round on the same base commit, which `route` drops because the first one
  already ran, now leaves the item's stored state alone (#1293). Before, it stored a fix request
  that no run carried out, so the item stayed in `fixing` and a code owner's approval merged
  nothing.

## 7.1.0

Autopilot records the flaky tests that a check's own retry hides, a writer can state the parts of a
split made by hand with `/nexkit split`, and items that 7.0 left stuck after a conflict round or a
deleted state comment move on again. The protocol is 1.1.

- With autopilot on, NexKit records a test that failed and then passed when its check ran it
  again, which a JUnit report marks with `<flakyFailure>` or `<flakyError>` (#1261). A flaky test
  fails no check and starts no fix round. Each test gets one `nexkit:flaky` issue, which a later
  record comments on while it is open, and its marker now carries a key for the test.
  - A pull request's round reads the JUnit files under a passing check's `results`, keeps none,
    and records each flaky test outside the files the pull request changed, at most 50 for each
    check (#1262). See [Flaky tests of passing checks](docs/checks.md#flaky-tests-of-passing-checks).
  - The hourly scheduled run reads the `.xml` files in the [`evidence.artifacts`](docs/checks.md#evidence-from-ci-runs)
    of the runs that passed on the default branch since the previous hourly run (#1263).
    Without `evidence.artifacts`, it downloads nothing. See
    [Flaky runs](docs/ci-on-the-default-branch.md#flaky-runs).
  - Playwright writes `<flakyFailure>` only with `includeRetries` set, and Maven Surefire with
    `rerunFailingTestsCount`.
- A writer comments `/nexkit split [#n ...]` on an issue to name the sub-issues of a split made
  by hand, such as at the deepest level of parts or after the issue was planned (#1277, #1278,
  #1279). NexKit records the split when the first part closes, and closes the issue by the rules
  of [Parent issues](docs/merges-and-waits.md#parent-issues). Before, such a parent always waited
  for a person. See [Commands](docs/commands.md#comment-commands).
- An issue whose own plan found that no change is needed closes as its plan decided, also when
  all its sub-issues are closed (#1276). Before, it stayed open and waited for a person.
- A conflict round that finds the base branch now merges cleanly reports its end to the engine,
  and the item goes back to where its last checks and review left it, such as `ready`, also when
  no automatic fix round was used (#1269, #1271, #1272). Before, the item stayed in `fixing` for
  good: an approval merged nothing, later conflicts started no round, and `/nexkit fix` was
  refused.
- After an issue's `### NexKit state` comment is deleted, the first state the next run stores
  takes the issue's open NexKit pull request as its change, at its head commit (#1270). Before,
  the item started as `new` with no change, so neither `/nexkit fix` on the pull request nor
  `/nexkit go` on the issue carried it on. See
  [Store the first state](docs/github-host.md#store-the-first-state).
- The engine reads `event.at` as UTC with a `Z`, `YYYY-MM-DDTHH:MM:SSZ`, with an optional fraction
  of a second that it cuts off and never rounds (#1253). Before, a fraction kept an item with
  `budgets.item.seconds` set from moving, and some other forms failed or ended a wait at once. Any
  other form, such as an offset like `+07:00` or a bare date, now gets an error answer that names
  `event.at`, and `serve` answers 400.
  Every time the engine writes is whole seconds with a `Z`. The GitHub host always sends that form,
  so NexKit on GitHub sees no difference; see [Times](docs/engine-events.md#events).
- The engine's rules live in one module for each concern, and one table says which states each
  round marker stays in (#1254, #1255). No answer or state document changes.
- The protocol is 1.1, with two optional fields: `stated` in `partEnded`, the parts a writer
  named, and `upToDate` in the result of `runAgent`, for a fix round that found its change
  merges cleanly into its base (#1271, #1278). A host of 1.0 sends neither and sees no change.
  See [Versions](docs/engine.md#versions).

## 7.0.1

Fixes found while NexKit ran 7.0.0 on its own repository.

- A repository's setup and check commands run without the step's runner files
  (`GITHUB_OUTPUT`, `GITHUB_ENV`, `GITHUB_PATH`, `GITHUB_STATE` and `GITHUB_STEP_SUMMARY`), as a
  sharded check's `count` already did (#1244). Before, a check could set the environment of the
  `verify` job's later steps, and anything a check wrote to the step summary filled the run's
  page.
- A command on a pull request whose head moved since NexKit last saw it, such as `/nexkit review`
  after a person's push, now acts on the new head (#1246). Before, the engine started the checks
  on the old head, refused the run's results for the new one and asked a person to act, though
  the checks and the review had passed.
- The README and every description of NexKit lead with the engine, which any host and any agent
  runtime can use (#1240).

## 7.0.0

Every decision of the loop is the engine's, `nexkit-engine`, and the GitHub host only reads
GitHub, carries out the engine's actions and shows the results. The engine speaks protocol 1.0,
which is now frozen, so a host other than GitHub can carry work through it. See
[The engine](docs/engine.md) and [Runners, policies and hosts](docs/engine-hosts.md).

- Each work item keeps its state in one state document, in a `### NexKit state` comment that only
  the App writes. Every command, approval, round end, merge, wait, retry and sweep step is the
  engine's answer to an event on that document. A test fails on a decision or a write outside the
  engine that no engine answer comes before (#536, #589).
- A host reaches the engine as a program, `nexkit-engine <call>`, or over HTTP with
  `nexkit-engine serve` ([D12](docs/decisions/d12-a-host-runs-the-engine-as-a-program-or-over-http.md)).
  The engine writes every stage's prompt from the host's words, workspace text and locations, so
  a finding, a conflict and what an agent may not change point at the host's own places (#864,
  #865, #900). A host can mark a check that no agent session can run (#1216).
- The protocol is 1.0. Its schemas are kept in `tests/golden/protocol/`, and a test fails on a
  change that 1.0 does not allow (#605). A new optional field is a minor version, as
  [Versions](docs/engine.md#versions) says.
- Each release publishes the engine's image, `ghcr.io/phuongnse/nexkit-engine:<version>`, after it
  passes the whole conformance suite over HTTP, and attaches the suite as
  `nexkit-engine-conformance-<version>.json` (#599, #600).
- Each agent run gets its stage's budget in tokens, time and model calls, and an item stops when
  its token or time budget runs out (#553, #554). NexKit keeps no money: `max_budget_usd` is
  removed (#539).
- Autopilot orders and holds issues by labels with a wave, which replace
  `autopilot.last_in_milestone_label` (#640).
- The pipeline's checkouts fetch only the base branch and the head, not every branch and tag
  (#1198).
- NexKit 6's open work is not imported. An issue that has NexKit 6's comments and no state
  document starts as a new work item, and those comments set none of its state (#916).
- The docs are rewritten as short pages that start from the reader's task, and tests keep each
  page, paragraph and list item within its size (#1071 to #1083, #1204).
- `nexkit-sandbox` proves both kinds of host on this release: `verify github` carried issues
  through the GitHub pipeline, and `verify app` carried requests through an application host
  whose agent works only through an MCP server (#320).

### Upgrade

- Change the refs only once no NexKit run is in progress and no NexKit pull request is open,
  since NexKit 7.0 does not read the open work of 6.x.
- Remove `autopilot.last_in_milestone_label`, and give that label a wave in `autopilot.labels`, as
  [Wave labels replace the last-in-milestone label in 7.0](docs/configuration.md#wave-labels-replace-the-last-in-milestone-label-in-70)
  says.
- Remove `max_budget_usd` from every stage and profile stage, as
  [Money limits removed](docs/configuration.md#money-limits-removed) says.
- After the upgrade, start each open issue again with `/nexkit go`.

## 6.13.1

- The release publishes the engine's image (#526). The release of 6.13.0 checked out one
  commit, so its check that the release's commit is on `main` failed, and
  `ghcr.io/phuongnse/nexkit-engine:6.13.0` was never published. The release's checkout
  now fetches `main`'s history, and `ghcr.io/phuongnse/nexkit-engine:6.13.1` is the first
  image of the engine. Nothing else changes from 6.13.0: from 6.12.2 or earlier, take the
  upgrade steps of 6.13.0 too, which add the workflow's `item` job.

## 6.13.0

An issue's commands and the rounds on its pull request wait in one queue, and autopilot writes
each item only from that queue. NexKit's decisions move one by one into an engine,
`nexkit-engine`, which the GitHub host asks; GitHub's behaviour stays NexKit 6's but where
this entry says otherwise.

- An issue's commands and the rounds on its `nexkit/issue-<n>` pull request share one
  concurrency group, `nexkit-<n>`, so two runs never write the same work item at once
  (#407). Before, the issue and the pull request had separate queues.
  - The workflow gets a read-only first job, `item`, which runs `nexkit item` to name the
    work item. It holds no App key and checks out no code of the repository.
  - `nexkit doctor` reports a workflow without the `item` job, and an `item` job that checks
    out another release than the pipeline.
  - A person's pull request, and a fork's pull request on a `nexkit/issue-<n>` branch, keep
    their own number as their queue.
- The autopilot sweep writes no issue or pull request itself (#467, #468). For each issue
  whose step writes, it sends a `step` dispatch, which carries the step out in the issue's
  queue, and waits for those runs to end. Parts of a split start one sweep later.
  `gh workflow run nexkit.yml -f command=step -f number=<issue>` moves one issue on by hand.
- A writer's approval of a NexKit pull request merges it from a `step` run in the issue's
  queue, which reads the approving review back from GitHub (#453). A head that moved since
  the approval is not merged.
- Under autopilot, a plan, a blocked `/nexkit go` or a blocked fix round whose recommended
  answer only closes the issue mentions `notify` in its own report, and no longer says that
  autopilot carries on (#327, #346). The sweeps after it do not mention them again.
- A comment of NexKit's App that anyone else ever changed is no record of NexKit's (#329):
  every reader ignores its markers, and autopilot leaves the item to a person. Deleting the
  changed comment hands the item back.
- NexKit reads each marker only at the position where it writes it, so quoted text from an
  agent or CI never passes for its record (#330).
- The engine (see [The engine](docs/engine.md)): the protocol's JSON Schemas, and
  `nexkit-engine step`, `prompt`, `sweep` and `serve`, which answers the same calls over HTTP.
  The release publishes its image, `ghcr.io/phuongnse/nexkit-engine:6.13.0`, with its build
  provenance, and refuses a version it already published (#318, #334).
  - The decisions that follow a plan, a blocked `/nexkit go`, a round's checks and review,
    a fix round, a lost command, a merge's refusals and waits, and the start of a new
    issue's first plan, are the engine's. A differential check against NexKit 6 shows the
    same outcomes, comments and times on GitHub.
- The pipeline installs claude-code 2.1.323 (#307).
- The configuration reference, *How it works* and the engine's page are split into pages by
  topic. Links to their sections may need a new page name.

### Upgrade

- **Add the `item` job** of `nexkit/templates/workflow.yml` at this tag to
  `.github/workflows/nexkit.yml`, with its checkout at the same ref as the pipeline. Give the
  `nexkit` job `needs: item` and the template's concurrency group. Without it, NexKit runs as
  before, but an issue's commands and its pull request's rounds may overlap, and
  `nexkit doctor` reports it.

## 6.12.2

- An issue that GitHub closes at the same moment as NexKit counts as closed (#303). After
  an automatic merge, GitHub closes the issue through the pull request's `Closes` line
  while NexKit closes it too; when GitHub's close landed between NexKit's read and its
  close, GitHub refused NexKit's close with `422` ("This issue was closed by another
  request"). The round's comment then said `Could not close #N: … Close it yourself.`
  about an issue that was closed, and the parent issues waited for the `issues: closed`
  run. In phuongnse/axis this happened on 27 of about 600 pull requests in ten days.
  - After a failed close, NexKit reads the issue again. A closed issue counts as closed:
    the round's comment says so, asks nobody to close it, and the parents close in the
    same round. Any other failure, or an issue still open, is reported as before.
  - The same holds when NexKit closes a pull request whose change its base branch already
    holds, while a pushed commit closes the issue: before, that round ended as
    `on_base_failed` and waited for a person.
  - Of the runs of sub-issues closed together, the one whose close of their parent lost
    leaves the parent to the other, instead of a `Could not check the parent issue` line.
    The `parent-closed` comment follows the close, so only the run whose close went
    through posts it.

## 6.12.1

- A fix agent's own merge of the base branch is published as a merge (#300). Before, when
  NexKit merged nothing and the agent ran `git merge` itself, the round's commit had a
  single parent: everything the base branch brought became the pull request's own change,
  and the protected-path check read it as the agent's edit. In phuongnse/axis#4534,
  `/nexkit fix Merge main and run the checks again` on a pull request of three Markdown
  files published about 40 files from `main` this way.
  - The fix prompt tells the agent not to merge anything itself: NexKit merges the base
    branch when the round needs it.
  - When the agent merged a commit of the base branch anyway, as git's `MERGE_HEAD` shows,
    the round publishes a merge with that commit as the second parent, the protected-path
    check counts only what differs from git's own merge, and the round's comment says the
    base branch was merged.
  - A merge of any other commit, or of another commit than the one NexKit merged, ends the
    round with an error, and nothing is published.

## 6.12.0

Agents read what an issue refers to, including every issue a part was split from, and ask
a person rather than guess when a text they need could not be read.

- Before the plan, implement, fix and review agents start, NexKit reads for them what the
  issue refers to, since they hold no GitHub token and cannot open a link (#296). Before,
  a part of a split saw neither the rule comments its issue linked nor the issues above
  it: in phuongnse/axis#4074 two of the steps a part needed lived only in its parent's
  discussion, and a rule agreed at the root of a nested split reached a part two levels
  down only when a plan agent happened to copy it.
  - A part gets the text and collaborators' discussion of every issue above it, up to
    the root, root first, through GitHub's sub-issue parents: parts the App filed, and
    issues that someone who can write opened, such as parts split by hand. The text of an
    issue above counts when NexKit or a writer wrote it, or a writer vouched for it, and a
    round NexKit started stops when someone without write access edited it after the
    vouch.
  - The comments, issues and pull requests of this repository that the issue, the issues
    above or collaborators' comments on them link to, outside code: at most 20 comments
    and 10 issues, the first linked first. A part reads the plan of each issue above it,
    which its text links.
  - Every link not read is listed with why: another repository, a review comment or a
    discussion, a text a person outside the collaborators wrote, past the limits, or one
    that could not be read. When the work depends on one of them, the plan asks a
    question with no recommended option and implement or fix stop blocked with one, so a
    person answers, not autopilot. The review checks the change against the rules the
    texts set.
  - The round's comment says what NexKit read for the agents (*Read for the agent*) and
    what it did not (*Linked but not read*), as do the log and the run summary.

  See *What an agent reads of the texts an issue links to* in [How it
  works](docs/how-it-works.md#agents). The `request` skill links such a comment rather
  than copy it.
- An issue three levels of parts deep, which autopilot splits no further, waits for a
  person to split it by hand into sub-issues or to implement it, rather than to make it
  smaller: its scope was set levels above, and its sub-issues read every issue above
  them.
- The plugin's `drive` skill is gone (#298). Autopilot already carries on wherever no
  person's judgement is needed, and the skill notified at the stops it leaves rather than
  decide; `notify` and `nexkit status` cover those.

### Upgrade

- **Stop a scheduled session that runs `/nexkit:drive`**, such as a Claude Code routine:
  the skill no longer exists. `notify` still mentions a person once at each stop, and
  `nexkit status` lists the stops under *Needs a person*.

## 6.11.3

- A plan that splits an issue into more than ten parts is never filed cut (#293). Before,
  the plan's record kept only the first ten parts, without a word: autopilot filed ten
  sub-issues and closed the parent when they were done. In phuongnse/axis#3288, parts
  11–17 of a 17-part plan were never filed, and four parents there lost their last parts
  this way.
  - The plan prompt says a split has at most ten parts, and that larger work becomes
    fewer, larger parts, each of which splits again when it is planned.
  - The plan's record keeps every part and how many there are. A plan with more than ten
    is planned once more, with a note that names both counts; a second such plan waits
    for a person. An open issue whose plan was recorded cut is counted from its comment's
    *Suggested split* and planned again, not filed cut.
  - A parent that autopilot split, whose latest plan lists more parts than it has
    sub-issues, such as a split cut short or one that stopped partway, is not closed. It
    waits for a person under *Needs a person*, and gets one comment with both counts when
    its sub-issues close. See [a parent has fewer sub-issues than its plan lists
    parts](docs/troubleshooting.md#a-parent-has-fewer-sub-issues-than-its-plan-lists-parts).
    A parent that a person split by hand keeps the parts that person chose.
- A plan comment always fits GitHub's limit of 65,536 characters. Before, GitHub refused a
  plan too long for one comment, and its run failed. Now each text longer than the most
  that fits is cut to it, marked `[…]`, and the comment says so; questions, titles,
  checklist items and protected paths stay whole. The parts autopilot files are what the
  comment shows. Before, a part's body was cut at 6,000 characters in the record alone.
- A parent's note that every sub-issue closed without one completed is posted once, even
  when a sweep's mention comes between the runs of parts that closed together.

## 6.11.2

- A Claude Code stop on a 403 that never reached the API, such as Cloudflare's challenge
  page for the runner's IP address (`API Error: 403 Attention Required! | Cloudflare`),
  is a transient error (#290). It runs again after the waits of
  [`retry.wait_minutes`](docs/configuration.md#transient-errors), and a stop after the
  last wait still waits for a person. Before, it waited for a person at once: in
  phuongnse/axis#3915 the issue waited about five hours for the owner to post
  `/nexkit go` again.
  - Claude Code reports Cloudflare's block and the API's own refusal of a key alike, as
    `api_error_status` 403 and `authentication_failed`. Only the API's answer carries its
    request id, so NexKit tells them apart by that, not by the page's text. A refused or
    wrong key (401, or a 403 with a request id) still waits for a person at the first stop.
  - An API error that Claude Code gives a typed kind (`api_error`), such as usage credits
    that are off or an organization's policy, is never transient, and a 429 is transient
    only when its text says it is a rate limit. A 401 or a 400 now waits for a person
    even when the CLI exited before the model answered, which counted as transient
    before.
  - A review stopped this way no longer says the review agent's secrets must be fixed
    while it runs again.

## 6.11.1

- A mention that needs a person, and the reason `nexkit status` gives, list what the person
  decides whole (#287): every checklist item a person decides with what the review found,
  every criterion the review could not verify, and every question of a plan or a blocked
  round with its options. Before, they quoted only the first, cut to 100 characters, then
  said "and N more". In phuongnse/axis#3911 the cut landed inside a link and the mention
  left out what the review found, so the owner had to open the round's comment to decide.
  - Each stays in a code span, as before, so a mention still reaches only `notify`.
  - Only a list longer than 12,000 characters, which keeps the run's marker within
    GitHub's limit on a comment, ends early, at the end of a word, and says that NexKit cut
    it and which comment has it whole.
  - A round that carries the approval over to a new head, and a person's pull request's
    round, list what the review found for each item too.

## 6.11.0

A blocked round that recommends changing the issue's scope plans again, and the parts of a
split prove and check what later parts rely on.

- A blocked `/nexkit go` whose recommended option changes the issue's scope, such as
  splitting it, doing other work first or widening it, starts `/nexkit plan` with the
  answers, not another `/nexkit go` (#283). Before, autopilot answered such an option and
  started `/nexkit go` again, which can create no issue: in phuongnse/axis#3864 two
  implement rounds ran, nothing was split, and the issue waited for a person.
  - Implement and fix rounds name these options in their questions' `replans`, and
    comments mark them *(needs a new plan: answer with `/nexkit plan` on the issue)*. An
    option that waits for work no issue holds yet is one of them.
  - The plan is asked for parts in `split` when the answer splits the issue or does other
    work first, and a plan that is too large splits as before. Autopilot still answers
    once in a row: the `/nexkit go` after that plan is the round its answers started.
  - A blocked fix round that recommends such an option waits for a person, since a new
    plan would leave its pull request behind.

  See *Answers and splits* in [Autopilot](docs/how-it-works.md#autopilot).
- A part of a split that later parts depend on gets acceptance criteria that prove end to
  end the behaviour they rely on, not only that it starts or answers (#284). The plan of
  a later part reads the earlier parts' text, state and latest plan, names what it assumes
  they do and checks it in the code; an assumption the code does not bear out, or a part
  still open, goes in its risks or questions. Before, in phuongnse/axis#3854, an earlier
  part merged with a criterion that never covered what the next part needed, and the gap
  showed only when that part was implemented.

## 6.10.1

- The state comment keeps no output of a passed check (#280), since no prompt reads it.
  Before, it kept up to 12,000 characters of every check of the latest feedback, so with
  many passed checks, shortening the comment to fit GitHub's limit cut the failing checks'
  output and then every finding, blocking ones too. In phuongnse/axis#3856, 13 passed
  checks held 107,569 characters, every finding became ` […]`, and fix rounds 2 and 3
  could only guess at the blocking finding.
  - A state an older release saved drops passed checks' output first, before anything a
    prompt reads is shortened. A state that fits is saved unchanged.
  - A check that passed in between still never counts as failing the same way after a fix.

## 6.10.0

With `parallel_checks`, the run summary shows the check jobs as a whole.

- `combine` writes a section to the run summary (#277): one line with the run's time so
  far, its wait before the first job started, and the time from the first check job's
  start to the last one's end; then one row per check job, longest first, with its
  result, its time and its checks' time. A failed, cancelled or resultless job is listed
  with what happened. A job that ended last without being the first row, as after waiting
  for a runner, is marked with how late it started. Before, finding the job the run
  waited for meant opening every job or reading the API.
  - The times come from the Actions API, so `combine` reads with `actions: read`, which
    the caller workflow already grants. It still never checks out or runs repository
    code. When the API cannot be read, the summary says why and the times are `N/A`.

  See [Logs, summary and artifacts](docs/how-it-works.md#logs-summary-and-artifacts).

## 6.9.0

Agents and people see what failed: a CI bug issue shows the failed step's error, prompts
show a failing check's failure lines and its real end, and nothing NexKit writes or
records is silently cut or refused for its length.

- A CI bug issue shows the end of each failed job's failed step, not the post-job cleanup
  (#266). The excerpt was the last 30 lines of the whole job log, which are always the
  post steps, so triage and people never saw the cause: in phuongnse/axis#3830, none of 10
  excerpts held the compiler error that broke every job.
  - NexKit finds the failed step from the log's step groups. Without one, it shows the end
    of the log before the post steps, and says so; a log without steps shows its end, as
    before.
  - A job log longer than the 64 MB a download reads keeps its end, not its start, for the
    issue and for the evidence of CI runs, with a note that it was cut.

  See [Autopilot](docs/how-it-works.md#autopilot) and
  [Evidence from CI runs](docs/configuration.md#evidence-from-ci-runs).
- A CI bug issue and its "It fails again" comments always fit GitHub's 65,536 characters
  (#265). Many failed jobs, or a second failed attempt, could pass it, and GitHub then
  refused the issue, so nobody heard of a broken default branch. When the whole text does
  not fit, every failed job keeps its link, failed steps and error annotations, the log
  excerpts share what is left evenly, and the text says what it shortened. The markers
  NexKit reads back stay whole.
- The fix and review prompts show a failing check's real end and the lines that report a
  failure (#267). The fix prompt showed the first 6,000 of the 12,000 characters NexKit
  stores under "End of output", so it lost the summary test runners print last.
  - Each check's result also keeps the first 20 lines before its last 12,000 characters
    that report a failure, so a failure that a long teardown follows is not lost.
  - The fix prompt shows those lines and the last 6,000 characters, the review prompt 10
    lines and the last 3,000, from the start of a line.
  - What NexKit kept of a failing check's output goes to a file the agent reads, and the
    prompt names it.

  See [Agents](docs/how-it-works.md#agents).
- A prompt says when it leaves out the comments older than the latest 30 of a discussion
  (#268), and the agent reads them whole from a file in `texts/`. Before, they were dropped
  with no note, so an early answer of a person could stop reaching the agent. The run's
  comment lists them with the shortened texts.
- A review with more than 30 findings keeps its blocking findings first in the state
  comment (#269), so the next rounds never lose one written after 30 suggestions. The
  record says how many it left out, and the next review's *Previous round* says so.
- The state comment always fits GitHub's 65,536 characters (#274). Three failing checks
  with long output, or one and a long review, could pass it, so the round could not save
  its state and the next fix round lost its feedback. NexKit now shortens what matters
  least first: failing checks' outputs, keeping their end and their failure lines, then
  findings other than blocking ones, and only then the rest. Each failing check's failure
  signature is recorded first, so a check that fails the same way after a fix is still
  found.

  See [State](docs/how-it-works.md#state).

## 6.8.1

- With `parallel_checks`, each check job keeps up to the larger of its even share of the
  round's 50 MB of result files and 25 MB (#262). Before, every job got only its share,
  whether it passed or failed, though a passing job keeps nothing: in a round of 13 jobs,
  each kept about 3.8 MB, so a failing end-to-end shard never kept its Playwright trace of
  15 to 20 MB, and the fix round could not read it. Now:
  - One job keeps 50 MB and two jobs 25 MB each, as before; 13 jobs keep 25 MB each.
  - The round's artifact grows only with the number of failing jobs.
  - Files past a job's budget are still left out and listed in its run summary, and the
    fix prompt says how much a check job keeps.

  See [Result files of failing checks](docs/configuration.md#result-files-of-failing-checks).

## 6.8.0

A command that stopped on a transient error runs again after growing waits, so an outage
of a few minutes or hours costs no person's time.

- A run that stops for a reason outside the work, such as an overloaded API, a lost runner,
  a `setup` command that failed on a registry or mirror, or GitHub's errors while
  `publish` writes, runs its command again after each wait of the new
  `retry.wait_minutes`, by default 15, 30 and 60 minutes (#259). Before, it ran once more
  at once, mostly inside the same outage, and a second stop waited for a person.
  - A stop after the last wait waits for a person, and its comment lists every error.
    `[0]` keeps the former single run again at once, and `[]` waits for a person at the
    first stop.
  - A wait holds no agent runner: the run that waits for paused commands starts it, as
    after a usage limit, and the hourly schedule starts what that run missed. `nexkit
    doctor` now wants the `schedule` trigger also for these waits.
  - The comment says which run again it is and when it starts, and from the second on the
    errors so far. Runs again are shown as `(retry N)`. A review that waits keeps
    `nexkit/review` pending.
  - `nexkit status` lists a waiting command as `retrying` with its time, not under *Needs
    a person*, and autopilot counts it as active. A new command replaces the wait.
  - The runs again still count against neither `fix.max_auto_rounds` nor
    `conflicts.max_rounds`.

  See [Transient errors](docs/configuration.md#transient-errors).

## 6.7.0

The `nexkit` CLI runs the release that a repository's workflow pins, so one installed
`nexkit` serves every repository.

- `nexkit status` and `nexkit doctor` judge a repository by the rules of the release that
  its `.github/workflows/nexkit.yml` pins in `nexkit_ref`, as corepack runs the package
  manager a project names (#256). Before, they judged it by the installed release's rules,
  and nothing said so when the two differed.
  - They fetch the pinned release once into `~/.cache/nexkit/releases` and reuse it. A
    branch, such as `main`, is looked up on each run and fetched again when it moved.
    Stderr names the release that runs and its folder, which holds that release's docs.
  - They fetch only a release tag or a branch, by its full ref. Anyone can add a pull
    request's ref or a commit to a repository's network, so for such a `nexkit_ref` they
    say so and run the installed release.
  - The installed release runs with no fetch when the pin is its own version, outside a
    repository with a NexKit workflow, for `nexkit init`, and with `--own-release` or
    `NEXKIT_OWN_RELEASE=1`.
  - When `nexkit_repository` names another repository, such as a fork, they fetch and run
    nothing unless `NEXKIT_KIT_REPOSITORY=OWNER/REPO` names it: otherwise cloning a
    repository and running `nexkit status` would run whatever code it points at.
  - The plugin's `status` and `drive` skills no longer clone the pinned ref themselves.

  See [Local commands](README.md#local-commands).

## 6.6.0

An agent reads an issue and its discussion whole, a person's pull request is judged on
nothing it never asked for, and the pipeline runs Claude Code 2.1.311.

- An issue's body and each collaborator's comment reach the agent whole, up to the 65,536
  characters GitHub keeps (#249). Before, NexKit cut the body at 20,000 characters and each
  comment at 4,000, ending in `[truncated]` that neither the prompt nor the round's comment
  explained, so a plan could plan on part of an issue and an agent ask a person for a text
  NexKit itself had cut.
  - The latest 30 comments still count, and each block of them, such as the discussion of
    the issue or of the pull request, holds at most 80,000 characters, latest first. An
    older comment past that keeps its first 1,000 characters in the prompt, with a note of
    its length and where the rest is.
  - NexKit writes each whole text it shortens to `texts/` beside `context.json`, outside
    the working tree; the agent reads it there, and the agent's artifact keeps it. The
    prompt's section *Texts this prompt shortened* names each one, and the agent reads
    them rather than ask a person for them.
  - The round's comment says which texts were shortened, so a person who answers the agent
    knows why it asks.

  See [Agents](docs/how-it-works.md#agents).
- A review of a person's pull request no longer keeps acceptance criteria that the reviewer
  made up from the pull request's text (#254). Such a pull request has no plan, so its
  review has no criteria to judge, but only the prompt said so. One marked `unmet` became a
  blocking finding and requested changes, and one marked `unverifiable` waited for a
  person. NexKit now drops them before it acts on the review.

  See [A person's pull request](docs/how-it-works.md#stages).
- The pipeline installs Claude Code 2.1.311, up from 2.1.285 (#251).

## 6.5.0

A sharded check's CI evidence takes one name, and a configuration that would stop NexKit
can no longer pass a person's pull request.

- `evidence.artifacts` takes any number of names, and a name ending in `*` takes every
  artifact of a run whose name starts with the part before it, such as
  `test-results-e2e-*` for each shard's `test-results-e2e-1`, `test-results-e2e-2` and so
  on (#245).
  - The limit of 10 names is gone. Before, an 11th name made NexKit refuse every command.
  - `*` may only end a name. Exact names work as before, and an artifact that several
    names match is downloaded once.
  - A round now keeps up to 250 MB of the runs' logs, annotations and artifacts, instead of
    the 50 MB that the result files of failing checks keep, since nothing uploads that
    folder again. What goes past it is left out, and the prompt, the log and the run
    summary say so, as before.

  See [Evidence from CI runs](docs/configuration.md#evidence-from-ci-runs).
- A person's pull request that changes `.nexkit/config.json` fails `nexkit/checks` on
  `/nexkit review` when NexKit would refuse that file (#246). Before, its checks and review
  passed, and once it merged NexKit refused every command, the one on the pull request that
  corrected it included.
  - `route` reads the file at the head through the API and loads it as `nexkit doctor`
    does. Nothing of the pull request runs, and the checks still come from the default
    branch's configuration.
  - The status's description and the round's comment name the error, whatever the checks
    and the review found. A file that loads, or a pull request that leaves it alone, runs
    as before.

  See [A person's pull request](docs/how-it-works.md#stages) and
  [Troubleshooting](docs/troubleshooting.md#setup).

## 6.4.0

A person decides what only a person may decide. NexKit gets through an outage of GitHub
Actions without waiting for anyone, and a check can split itself into as many shards as it
needs.

- A `review.checklist` item can be one that a person decides:
  `{"text": "...", "person": true}`, for example one that accepts a risk (#238).
  - When the review finds it not met, it is no blocking finding, and no fix round starts,
    since a fix could only undo the change.
  - When nothing else blocks, the round ends `ready` without a merge: `nexkit/review` fails
    with "A person decides …", the round's comment lists the items with their evidence,
    and `notify` is mentioned once.
  - A writer's approval of that commit accepts the items and turns `nexkit/review` green;
    with `merge.auto`, NexKit then merges. An approval of an older commit does nothing.
  - Beside other blocking findings or failing checks, the fix round still starts for
    those.

  See [Review checklist](docs/configuration.md#review-checklist).
- A command that autopilot started, or an automatic round, whose run GitHub never started
  or that ended without a report, starts again (#239):
  - at once, then 30, 60 and 120 minutes after its last start;
  - after that, it waits for a person, with a reason that names an outage of GitHub
    Actions;
  - a run whose agent or review job ran to its end starts once more only.

  A round that started the next one by itself, or a run that continues a paused one, now
  starts that run once more when it has not started after `autopilot.lost_after_minutes`,
  instead of waiting six hours for a person. See [A command or round did not
  start](docs/troubleshooting.md#a-command-or-round-did-not-start).
- A run of a watched workflow on the default branch that failed with no failed job,
  because GitHub never created some of its jobs, is no longer recorded at once (#240):
  - The latest run's failed jobs run once more, as before.
  - Such a run that then passes, or that a newer run overtook, is recorded only when
    another run of the workflow did the same within a day.
  - Its record names the jobs that GitHub never created and points at an outage before a
    cause in the repository.

  An overtaken run is never run again, since that could deploy an old commit over a newer
  one.
- A question of a plan or a blocked `/nexkit go` may offer one option that only closes the
  issue, which the comment marks *(NexKit closes the issue as not planned)* (#241).
  - A writer who picks it with `/nexkit go <option>` or `/nexkit plan <option>`, or with
    autopilot in a plain comment, has NexKit close the issue as not planned, with no agent
    run.
  - Agents offer closing only that way, and a fix round never offers it.
  - Autopilot no longer answers a recommended close on its own, unless it is a round's one
    recommendation together with its finding that no change is needed.

  See [A question without a recommended
  option](docs/troubleshooting.md#a-question-without-a-recommended-option-or-asked-again).
- A check can run in as many shards as a command prints when the round starts (#242):
  `"shards": {"count": "<command>", "max": <2-20>}`, with `parallel_checks`.
  - A new `shards` job, which has a read-only token and no secrets, runs `count` on the
    head.
  - NexKit then runs `<name>-1` to `<name>-N`, each a check of its own with
    `NEXKIT_SHARD=k/N`. A shard's `NEXKIT_CHECK_VERIFIED_SHA` applies only while N stays
    the same.
  - A `count` that fails, or that prints no number from 1 to `max`, fails the check, and no
    shard runs.

  See [Parallel checks](docs/configuration.md#parallel-checks).

## 6.3.1

- A merge after an approval, at a sweep or at the end of a round no longer mentions anyone
  when a person merged or closed the pull request first (#235). This happens when an owner
  approves a pull request and merges it in the same minute. Before, NexKit found the issue
  closed by that merge and mentioned `notify` to "merge the pull request or close it"
  (`merge_issue_closed`), though there was nothing left to do. Now:
  - Every merge reads the pull request before its issue. One that is already merged or
    closed ends the round as `pull_closed`, with no mention. This includes a merge that
    GitHub refused because another merge landed while NexKit tried.
  - After an approval or at a sweep, the round's comment stays as it was.
  - A pull request reopened after such a round waits for a person, who approves it (NexKit
    then merges it) or comments `/nexkit review`.
  - A pull request that is still open, whose issue a person closed, still waits for a
    person as `merge_issue_closed`.

  See [Failure handling](docs/how-it-works.md#failure-handling).

## 6.3.0

NexKit keeps finished work: a round that did its work is published, asked again for its
result, or run once more, instead of waiting for a person; and autopilot closes a parent
issue whose parts are done instead of asking you to.

- An implement round that changed files and returned `done` publishes its change even
  when the agent also wrote a note in `no_change` (#229). The note goes to the pull
  request's *Notes for the reviewer* and to the round's comment, and the issue stays open.
  Only a round that changed no file closes the issue with its finding.
- A session that did its work but gave no result that fits the stage's schema, such as one
  that ended as `error_max_structured_output_retries`, is asked once for its result alone,
  with what was wrong, and keeps its changes (#230). The request gets at most 10 minutes
  and the `max_budget_usd` the first run left. When it gives none either, NexKit runs the
  command once more, as after a transient error. Fields whose empty value means the same as
  leaving them out, such as `questions`, `blocker`, `outside_plan` and `reviewer_notes`,
  take that value instead of failing. See *A result that does not fit* under
  [Agents](docs/how-it-works.md#agents).
- A push, fetch or GitHub API call of `publish` that fails on a server error, a rate limit
  or a dropped connection is tried again after 10, 30 and 60 seconds; a refusal, such as a
  protected branch, fails at once (#231). When every try fails, or the `publish` job ends
  without its outcome, NexKit runs the command once more. A pull request or comment that
  GitHub created on a try it answered with an error is not created again. See [Failure
  handling](docs/how-it-works.md#failure-handling).
- With `close_parent_issues`, an autopilot sweep closes a parent issue whose sub-issues are
  all closed, one of them completed, with the same comment as after the last part's merge,
  instead of mentioning a person (#232). A sweep no longer mentions anyone on an issue that
  closed while it ran.
- Claude Code now keeps each session under an id NexKit gives it, so that it can be asked
  again: on the runner, or in your own Claude Code session store when you run NexKit
  locally.

## 6.2.0

Each mention says what to do and why, autopilot follows labels you choose, an approval is
enough for NexKit to merge a pull request GitHub refused, and `nexkit status` is fast and
judges by the configuration the pipeline uses.

- Every mention of `notify`, and every reason under *Needs a person* in `nexkit status`,
  says what to do, why NexKit does not do it itself, and where to look: the question, the
  error, the failing checks, the criteria to confirm (#221). A refused merge names the rule
  and the step that unblocks it, such as a code owner's review with the files, their lines
  and their owners. Text from an agent, GitHub or a person, and logins, are in code spans,
  so a mention reaches only `notify`. See [What a mention
  says](docs/troubleshooting.md#what-a-mention-says).
- An approval by a writer merges a NexKit pull request whose merge GitHub refused, or one
  left `ready` with criteria to confirm, on the head its checks and review passed, with the
  guards of every merge (#224). With autopilot, each sweep also merges one that GitHub now
  reports as mergeable, such as after a rule changed. See [Automatic
  merge](docs/configuration.md#automatic-merge).
- Autopilot follows labels (#223): `autopilot.priority` lists the labels whose issues go
  first, also without a milestone; `autopilot.labels` gives a label a `wave`, which waits
  for the lower waves of its milestone, or `hold`, which starts nothing for the issue, not
  even its automatic rounds and merge, until the label is removed. NexKit labels the issues
  it opens `nexkit:ci`, `nexkit:dependabot` and `nexkit:flaky`, which the default priority
  lists, so the order stays as it was. Adding or removing a label starts a sweep. See
  *Labels* under [Autopilot](docs/configuration.md#autopilot).
- `nexkit status` judges with `.nexkit/config.json` on the default branch, as the pipeline
  does, and warns when the checkout's differs; `--local-config` previews the checkout's
  (#222). Without a valid configuration it stops and says why.
- `nexkit status` reads in a few batched GraphQL queries and says how far it got on stderr
  (#225): on a repository with 111 open issues it takes about 16 seconds instead of minutes.
- `nexkit doctor` names a CI workflow that runs the commands of `checks` on a person's
  branch, which `/nexkit review` runs there too (#227). See [Reviewing your own pull
  requests](docs/configuration.md#reviewing-your-own-pull-requests).
- A read from GitHub that timed out, or a dropped connection, is tried again like a network
  error instead of stopping the run.

### Upgrade

- **Update three more parts of the caller workflow**, which `nexkit init --force` writes
  too: the job's `if:` lets approvals through
  (`contains(fromJSON('["changes_requested","approved"]'), github.event.review.state)`),
  the concurrency group gives an approval a group of its own (`approved-<number>`), and the
  `issues` types add `labeled, unlabeled`. Until then an approval starts nothing, and
  `nexkit doctor` says so.
- **Replace `autopilot.last_in_milestone_label`** with `"labels": {"<label>": {"wave":
  1}}`, as `nexkit doctor` shows. It still works through 6.x, but two issues with that
  label now run side by side; give one a higher wave to keep them in order.
- **Let a CI workflow that runs `checks` on every branch run on the default branch only**,
  when `nexkit doctor` names it, and require `nexkit/checks` instead of its jobs.
- `nexkit status` now reads the configuration on the default branch; pass `--local-config`
  to judge with the checkout's.

## 6.1.0

A writer can vouch for an issue that autopilot leaves alone, `/nexkit review` checks and
reviews your own pull requests, such as a NexKit upgrade, and autopilot can turn Dependabot
advisories into issues. NexKit also cleans up the branches of its closed work.

- `/nexkit trust`, commented by a writer on an issue that autopilot leaves alone, makes
  autopilot take it, with the parts of its split (#213). An edit of its title or text by
  someone without write access ends that: a round NexKit started stops before setup and any
  agent (`agent_untrusted`), and a merge stops too (`merge_untrusted`), until a writer
  comments the command again. `nexkit status` and the mention name the command. See
  [Vouching for an issue](docs/configuration.md#vouching-for-an-issue).
- `/nexkit review` from a writer works on any pull request from a branch of the repository,
  and sets `nexkit/checks` and `nexkit/review` (#217). On a person's pull request it never
  pushes, starts a round or merges; the reviewer gets no plan and reviews protected paths
  like any other code. A pull request from a fork runs nothing. See [Reviewing your own pull
  requests](docs/configuration.md#reviewing-your-own-pull-requests).
- `autopilot.dependabot` names the lowest severity of Dependabot alert that gets an issue
  (#215). Each sweep opens one issue per advisory, in no milestone, which autopilot plans
  right after the bug issues for CI. It needs the App's *Dependabot alerts: read*
  permission; without it, or with alerts off, the sweep opens nothing and `nexkit status`
  and `nexkit doctor` say which is missing. See [Dependabot
  advisories](docs/configuration.md#dependabot-advisories).
- With *Automatically delete head branches* on, NexKit deletes the branch of a pull request
  it closes without merging, and each sweep deletes up to three `nexkit/issue-<n>` branches
  of closed work (#218). It keeps a branch whose commits nothing else holds.
- `nexkit doctor` fails on a workflow in `merge.after_workflows` that a push to the default
  branch also starts, and on an `autopilot.last_in_milestone_label` the repository lacks
  (#214). `nexkit init --last-in-milestone-label LABEL` sets it and creates the label.
- *Every other repository* in [The GitHub App](docs/configuration.md#the-github-app) links
  the App's settings page, where the App ID and a new private key are (#216).
  `nexkit init --app-slug` stops before it writes anything when the App's secrets are
  missing, with those links and the command that sets them.

### Upgrade

- **Take the default branch out of the `push` trigger** of each workflow in
  `merge.after_workflows`, or the workflow out of that list: it runs twice after each merge.
  `nexkit doctor` now names each such workflow.
- **Comment `/nexkit trust`** on each part that a release before 6.0.0 created, once you
  have read it: autopilot leaves those alone, and `nexkit status` lists them.
- **Optional:** to use `autopilot.dependabot`, add *Dependabot alerts: read* to the App's
  permissions, accept it on the installation, and turn on Dependabot alerts.

## 6.0.0

NexKit acts on GitHub as a GitHub App of your own, so its pushes, pull requests and merges
count like a person's: they start your workflows, its runs send `workflow_run`, and rounds
can merge changes to `.github/workflows/`. Autopilot also takes issues from workflows you
trust, runs an issue last in its milestone, and every plan and review answers your own
checklist. See [The GitHub App](docs/configuration.md#the-github-app).

- NexKit writes only as a GitHub App, set in `github_app` (#206). Each job that writes mints
  a token for the repository with only what it needs; `github.token` only reads. The jobs
  that run an agent hold neither the App's key nor a token: `agent` and `review` are now
  reusable workflows of their own (`pipeline-agent.yml`, `pipeline-review.yml`), so their
  runners get only their agents' secrets.
  - `nexkit init` creates the App with GitHub's App manifest flow and sets its two
    secrets, or with `--app-id ID --app-private-key FILE` checks that an App you have is
    installed and sets them. `--app-name` chooses its name, and `--app-slug` names an App
    whose secrets an organization holds. Each owner keeps one App for all their
    repositories.
  - `nexkit doctor` checks the settings, the secrets and, with
    `--app-id ID --app-private-key FILE`, the App's permissions and its installation.
  - A run without `github_app` stops at its start with what to do, and so does one that
    gets no token.
  - What NexKit's App writes is NexKit's; what the Actions bot writes no longer counts,
    since your CI on an agent's code can write as it.
  - Gone with the Actions token's limits: `publish.push_token_secret`, merges held back
    for workflow files, the `needs_merge` outcome, and the `nexkit-sweep` job at the end
    of after-merge workflows. `merge.after_workflows` is now a choice to save runners.
  - The run that waits for paused commands waits with `github.token` and mints the App's
    token after the wait, since a token lasts an hour.
- `autopilot.trusted_workflows` lists workflow files whose issues autopilot takes (#205).
  The issue's first line holds a marker that names the run that opened it, and GitHub's
  record of that run must show the listed file, the default branch, an event a writer or a
  schedule controls, and that it ran when the issue was opened. An edit by someone without
  write access leaves the issue alone. See
  [Issues from a workflow](docs/configuration.md#issues-from-a-workflow).
- `autopilot.last_in_milestone_label` names a label for an issue that runs only once every
  other issue of its milestone is closed, including issues opened later and the parts of a
  split, with no *blocked by* marks (#207). `nexkit status` names what it waits for. See
  *Running an issue last* under [Autopilot](docs/configuration.md#autopilot).
- `review.checklist` lists short rules that every plan and review answers one by one (#208).
  An item not met requests changes like a blocking finding, and a review that leaves an
  item out gives no verdict. See [Review checklist](docs/configuration.md#review-checklist).
- The action `phuongnse/nexkit/cache@<ref>` restores the caches that `.nexkit/config.json`
  names, and saves them on the base branch under the keys NexKit restores, so a repository
  states its caches once (#209). `nexkit doctor` warns when `cache` is set and no workflow
  saves them. See [Caches](docs/configuration.md#caches).

### Upgrade

- **Set up the GitHub App before the new refs reach the default branch.** Runs of this
  release stop at their start without it, and `publish.push_token_secret` is refused. Follow
  [Moving to the GitHub App](docs/configuration.md#moving-to-the-github-app): create the
  App once per owner, install it on the repository, set its two secrets, and replace
  `publish` with `github_app` in `.nexkit/config.json`.
- **Upgrade between rounds.** NexKit no longer reads what the Actions bot wrote, so an issue
  with a plan is planned again, a pull request starts its automatic rounds afresh, and a
  run under way is not picked up. Close the bug issues that autopilot opened as the Actions
  bot; the next failure opens a new one.
- **Shrink the workflow's permissions** to `contents`, `issues`, `pull-requests`, `actions`
  and `checks`, all `read`, as `nexkit init` writes it. A workflow that lists secrets one by
  one also passes `NEXKIT_APP_ID` and `NEXKIT_APP_PRIVATE_KEY`.
- **Remove the workarounds** for the Actions token: the push token secret, each
  `nexkit-sweep` job, CI that left NexKit's branches out, and a workflow's `push` trigger
  for the default branch when it is also in `merge.after_workflows`, which would run twice.
- **Keep your CI's permissions low**: NexKit's pushes now run it on code an agent wrote.
- **Replace hand-written cache steps**, if you have them, with
  `uses: phuongnse/nexkit/cache@v6.0.0` in the workflow that saves them.

## 5.9.1

- A setup command or check ends when its shell exits, with the shell's exit code, and a
  time-out always stops it (#201). Before, NexKit waited for end of file on the command's
  output, so a process that left the command's process group and still held that output
  (through `setsid`, `sudo` with a terminal, or a daemon) kept the command running. Even
  at its time-out NexKit waited for that process, until the job's own time-out cancelled
  the job, leaving no result and no output. Now:
  - At the time-out, NexKit kills the process group, reads the output for at most
    5 more seconds, and fails the command with exit code 124 and the output so far. A
    setup that hangs fails as `setup`.
  - A command that exits while a process it started still holds its output gets the same
    5 seconds, then counts with its own exit code, and the output says so. That process
    keeps running, so a service that `setup` starts in the background stays up for the
    checks and the agent. See [Checks](docs/configuration.md#checks).
- The bug issue that pull requests in `ci_waiting` wait for starts even when they fill
  `autopilot.max_parallel`, and so do its parts when it is split (#202). Before, it waited
  for a place that the waiting pull requests held, and nothing moved, without a mention.
  It counts toward the limit once started, so nothing else starts beyond it; any other
  issue still waits for a place. See [Autopilot](docs/configuration.md#autopilot).
- The parts of an issue NexKit opened for a CI failure or for flaky runs are trusted, as
  the parts of any trusted issue are. Before, they waited for a person as opened by the
  Actions token.

## 5.9.0

NexKit decides from structured data where it read free text: whether a blocked round
closes its issue, the kind of a round, and why GitHub refused a merge.

- A blocked implement round closes its issue only when its recommended option does
  (#196). Each question of an implement round has `closes`: the number of the option that
  closes the issue with the `no_change` finding, or 0. Autopilot closes the issue only
  when that option is the recommended one; before, any text in `no_change` closed it, even
  when the agent recommended waiting. Any other blocked round is answered or waits like
  other blocked rounds, whatever `no_change` says. A round from before this release has no
  `closes`, so it never closes its issue. See
  [An issue closed as `no_change` that still needs a change](docs/troubleshooting.md#an-issue-closed-as-no_change-that-still-needs-a-change).
- A round's run marker holds its `action` and `kinds`, which autopilot and the conflict
  rounds read instead of the display text `trigger` (#197). Markers from before this
  release are still read from `trigger`.
- A refused merge is classified from GitHub's data instead of the wording of its error
  (#198): a base branch that moved during the merge from its tip before and after, a head
  that moved from a 409 or the pull request's head, a branch behind its base from
  `mergeable_state`, and required checks that failed or have not passed from the base
  branch's rulesets and classic protection, the head's check runs and commit statuses,
  and the checks GitHub marks as required on the pull request. A fix round gets the names
  of the failed checks from this data. The wording counts only for required checks that
  have not reported, when the token cannot read classic protection. See *Why a merge was
  refused* in [Failure handling](docs/how-it-works.md#failure-handling).
- The implement prompt describes each array of the result as a list of strings. The agent
  sometimes wrote `changes` as Markdown bullets, and when it did so every try, the round
  ended with `error_max_structured_output_retries`.

## 5.8.0

CI on the default branch can follow the work that lands without running after every
merge, and without a `schedule`, which GitHub may delay or drop.

- An entry of `merge.after_workflows` may be `{"workflow": "ci.yml", "every": 5}` (#193).
  After each merge, NexKit reads the workflow's latest run on the base branch, whatever
  started it and however it ended, and counts the commits on the base branch since that
  run's commit; once the count reaches `every`, it starts the workflow. It keeps no count
  of its own, so a person's push that ran the workflow starts the count again. It starts
  none while a run on the base branch is queued or in progress, and starts it when in
  doubt: without a run there, when that run's commit is no longer on the branch, or when
  GitHub could not tell. A start that failed is tried again at the next merge. The
  round's comment says, for a workflow it did not start, how many of its commits have
  come. Its runs are watched like those of every entry. A plain file name still starts
  after every merge. `every` is an integer from 1 to 1000, which `nexkit doctor` checks.
  See [Automatic merge](docs/configuration.md#automatic-merge).

## 5.7.1

- A check gets `NEXKIT_CHECK_VERIFIED_SHA` only from rounds that ran the same `setup`
  commands, as `unaffected_by` already compared (#190). Before, a check could skip work
  against a commit where it passed under another setup. Rounds from before 5.7.0, which
  recorded no setup, give no commit, so each check runs in full once after the upgrade.
  An implement round that NexKit stopped in its checks now keeps its setup, so the checks
  that passed there still count, for `unaffected_by` too.
- The example in [Skipping work that a change cannot
  affect](docs/configuration.md#skipping-work-that-a-change-cannot-affect), and the setup
  skill, no longer fall back to `NEXKIT_VERIFIED_SHA` when `NEXKIT_CHECK_VERIFIED_SHA` is
  unset (#190). It is unset when the check's `run` or `setup` changed or the check is
  new, and then the last round whose checks all passed never ran it that way: a check
  that followed the example could skip work that never passed.

### Upgrade

- **Check your check scripts** for a fallback to `NEXKIT_VERIFIED_SHA`, such as one
  copied from the earlier example, and fall back to `NEXKIT_BASE_SHA` only:

  ```sh
  since="${NEXKIT_CHECK_VERIFIED_SHA:-${NEXKIT_BASE_SHA:-}}"
  ```

## 5.7.0

A check that a change cannot affect no longer waits for a runner. When `main` moves and
NexKit brings waiting pull requests up to date, a check whose paths did not change since
it passed counts as passed without a job of its own.

- A check can list the paths it never reads in `unaffected_by`, as globs: `*` stays in a
  folder, `**` crosses folders, and a `!` pattern takes paths back out, the last pattern
  that matches deciding (#187). In an automatic `/nexkit review`, such as the one after
  NexKit updated a branch from its base, `route` compares the round's commit with the
  latest commit on which the check passed with the same `run` and `setup`; when GitHub
  lists every changed path, and the list names them all, the check is skipped. Its job
  leaves the check matrix (with `parallel_checks`, a job of several checks only when all
  are skipped), and when every check is skipped no `verify` job runs; the review still
  does. The skipped check counts as passed, is recorded on the new commit, and the
  round's comment, the run summary and a notice name it with the commit it was compared
  with. At any doubt the check runs in full: a person's `/nexkit review`, implement and
  fix rounds, a check without such a commit (also in its first round after this
  upgrade), a commit that does not descend from it, and a comparison of 300 files or
  more. `nexkit init --check-unaffected NAME=GLOB` writes the list, and `nexkit doctor`
  rejects a pattern that is not a valid glob. See [Checks that a change cannot
  affect](docs/configuration.md#checks-that-a-change-cannot-affect).

## 5.6.0

Two ways to spend less runner time when many pull requests merge one after another:
watching CI on the default branch without starting it after every merge, and letting a
check skip work that passed in an earlier round, also one NexKit stopped.

- `autopilot.watch_workflows` lists workflow files whose runs on the default branch
  autopilot watches as it watches `merge.after_workflows`, whatever started them, such
  as a `schedule`, a person's push or a dispatch: their failed jobs run once more, a
  second failure opens a `bug` issue planned first, and pull requests that fail the same
  way wait (#183). NexKit never starts them after its merges, so a scheduled run can
  replace a run after every merge. A workflow is in one of the two lists, not both. To
  start a sweep as soon as such a run ends, name the workflow in the `workflow_run`
  trigger of `.github/workflows/nexkit.yml`, as `nexkit init --watch-workflow FILE`
  writes it; it needs no `nexkit-sweep` job. `nexkit doctor` checks the trigger and each
  listed file. See *Watching CI that NexKit does not start* under
  [Autopilot](docs/configuration.md#autopilot).
- Each check gets `NEXKIT_CHECK_VERIFIED_SHA`, in its own environment: the latest commit
  of the pull request on which that check passed with the same `run` command (#184). A
  round's comment records the checks that passed on its head, also when other checks
  failed. A round NexKit stops as `superseded` records the checks of the check jobs that
  had finished, with `parallel_checks`. The check decides what to skip, as with
  `NEXKIT_VERIFIED_SHA`; the variable is unset, and the job log says why, without such a
  commit. See [Skipping work that a change cannot
  affect](docs/configuration.md#skipping-work-that-a-change-cannot-affect).

## 5.5.0

When the base branch moves while a round runs, which happens often with several issues
at once under GitHub's *Require branches to be up to date before merging*, NexKit no
longer spends a whole round of checks that could never lead to a merge. See *A base
branch that moved while the agent worked* under [Stages](docs/how-it-works.md#stages) and
*Stopping a round in its checks* under
[Work without a command](docs/how-it-works.md#work-without-a-command).

- When the base branch moved while an implement or fix round's agent worked, and its
  rules want pull requests up to date, `publish` merges the base branch's tip after the
  round's commit when it merges cleanly, so the checks run on a head that can merge
  (#177). NexKit reads the rule from the branch rules API, or from classic branch
  protection when its token may read it; a rule it cannot read counts as off. When the
  tip brings workflow changes and NexKit pushes with the Actions token, the merge is left
  out, as before.
- With `conflicts.auto_resolve`, a round whose commit conflicts with the base branch's
  tip still pushes it, but runs neither its checks nor its AI review, and starts the
  conflict round at once, within `conflicts.max_rounds` (#177). With those used up, it
  ends as `conflicting` and waits for a person.
- When the base branch moves while a round runs only its checks (`verify`, `combine`),
  and its head now conflicts with it, or lacks its tip under up-to-date rules, NexKit
  stops that run and starts the conflict round, or an update of the branch with
  `/nexkit review`, at once (#178). A round in any other job, or still queued, goes on.
  The stopped round ends as `superseded`, runs no `report` or `finish`, and counts
  against neither `fix.max_auto_rounds` nor `conflicts.max_rounds`; when the next round
  cannot start, it ends as `stop_failed` for a person.

## 5.4.0

A pull request whose change another pull request already landed on its base branch no
longer spends rounds until a person steps in: NexKit closes it, and its issue as
completed, as a merge would. See *A pull request brought up to date that changes nothing*
under [Stages](docs/how-it-works.md#stages).

- Before each round, review or merge try on a pull request, NexKit asks GitHub whether it
  still changes a file against its base branch (#174). When it does not, for example
  after NexKit merged the base branch into it, no round runs: NexKit closes the pull
  request without merging and its issue as completed, with outcome `already_on_base`.
  The round's comment and a comment on the issue name the base commit that brought the
  change, when NexKit can tell one. A command on such a pull request, by a person or by
  NexKit, goes to the `maintain` job, which closes it; a merge try closes it at once. A
  pull request whose own change differs, however small, goes on as before.
- A fix round checks the same in its `agent` job, with git, before setup and the agent,
  since the base branch may have moved after the round started. Such a round runs
  nothing, gives back its automatic round, and names the oldest base commit that already
  holds the change.
- `nexkit status` lists these pull requests under `recent_closed` (text: *Recently closed
  by NexKit without merging*), not as waiting for a merge or a person.

## 5.3.1

- A pull request behind its base branch whose merge GitHub refuses because required checks
  are "expected", such as "2 of 2 required status checks are expected.", is brought up to
  date rather than left waiting (#171). Under branch protection that wants branches up to
  date, GitHub reports checks that passed on a head behind its base as expected, so they
  never pass. When GitHub reports the pull request as `behind`, NexKit now updates it from
  the base branch with `conflicts.auto_resolve`, as for a branch that is out of date, and
  the approval carries over when the change is the same. Pull requests already waiting
  this way move on at the next autopilot sweep, however long they waited, with no
  command. See [Failure handling](docs/how-it-works.md#failure-handling).

## 5.3.0

Rounds can take as long as their slowest check rather than the sum of all, and branch
protection that wants pull requests up to date no longer costs a second AI review for each
merge. See [Parallel checks](docs/configuration.md#parallel-checks) and
[Stages](docs/how-it-works.md#stages).

- With `"parallel_checks": true`, each check, or each `group` of checks, runs in a
  `verify` job of its own, at once, with the same rules: no secrets, a read-only token and
  the published commit (#167). A new `combine` job, which runs no repository code, joins
  their results into the one `nexkit-checks` artifact, in the order of `checks`, so
  statuses, the review and the next fix round see the same result as with one job. Each
  job keeps its share of the 50 MB of result files. With the setting off, the single
  `verify` job runs as before. `nexkit init` takes `--parallel-checks` and
  `--check-group NAME=GROUP`.
- When NexKit brings an approved pull request up to date with its base branch, because
  branch protection wants it, and the merge has no conflict, the review job compares the
  change with git before any agent (#168). When the pull request's own change is the one
  the review approved, the approval carries over: no review agent runs, the checks run on
  the new commit, and NexKit merges when they pass, or starts a counted automatic fix
  round when they fail. Otherwise the review runs as before, and the round's comment says
  why.

## 5.2.0

NexKit leaves alone an issue that a person closed while its round ran, cleans up the
branches of the pull requests it merges, and no longer closes an issue on an empty
finding. See [Automatic merge](docs/configuration.md#automatic-merge) and
[Stages](docs/how-it-works.md#stages).

- A plan or `/nexkit go` whose issue a person closed while it ran publishes nothing: no
  branch, no pull request, no plan (#162). The run ends as `issue_closed` and needs
  nobody. When the issue is reopened, it waits for a person. NexKit never merges a pull
  request whose issue is closed: the round ends as `merge_issue_closed`, the pull request
  stays open for a person, and `notify` is mentioned.
- When the repository's *Automatically delete head branches* setting is on, NexKit
  deletes the `nexkit/issue-<number>` branch of each pull request it merges, as GitHub
  does after a person's merge (#163). A branch that an open pull request targets stays,
  and a delete that fails leaves the merge as it is.
- A `no_change` with no text once quotes and whitespace are removed, such as `""`, is no
  finding (#164). Such a plan shows no *No change needed* section and goes on to its
  change, where autopilot closed the issue before.

## 5.1.0

Fewer runs for nothing after a failure outside the repository, such as a download host
that refused requests for an hour. Plans read the CI runs' logs, a change that only a
person can make stops for that person, a failure that has passed since closes its issue,
and one failure opens one issue. See
[Evidence from CI runs](docs/configuration.md#evidence-from-ci-runs) and
[Autopilot](docs/configuration.md#autopilot).

- A plan for an issue that names CI runs gets the same evidence as the implement round:
  the end of the failed jobs' logs and their annotations (#154). The read-only plan agent
  may read the evidence folder, so a plan starts from the cause the logs show.
- The plan prompt lists the protected paths. A plan whose change needs them names them
  in the plan's new `protected_paths`; only paths that really are protected count (#155).
  The plan comment says a person makes that change by hand, and autopilot waits for a
  person instead of starting `/nexkit go`.
- An implement or fix round whose change needs protected paths stops as `blocked` with
  them in `protected_paths`, and autopilot answers none of its questions, whatever it
  recommends (#156).
- The evidence of each CI run says whether a newer run of its workflow passed on the
  default branch since (#157). A plan or implement round may then find that a failure
  from outside the repository has passed and needs no change (`no_change`, now in plans
  too). Autopilot closes the issue with the finding, and the comments link the run that
  passed.
- A failed step without an annotation that names the failure is keyed by the step and
  its first error annotation, not by its job (#158). The same failure in several jobs,
  or in several workflows of `merge.after_workflows`, opens one issue whose records list
  each job and workflow, titled like 'Step "Run actions/setup-dotnet@v5" in 3 jobs of
  ci.yml fails at times on main'. An issue opened for one job's step keeps getting that
  job's records.
- Sweeps read every open issue NexKit opened and every one updated in the last day,
  instead of its 100 newest issues and pull requests, so a run that an issue recorded is
  never recorded again on a new issue (#159).

## 5.0.0

Autopilot can take every open issue, across milestones, with *blocked by* relationships
as the only order. Several stops for a person and several hour-long waits are gone. And
what people, and a scheduled agent playing them, do around NexKit is now in NexKit's own
docs and skills. See [Autopilot](docs/configuration.md#autopilot),
[Who does what](docs/how-it-works.md#who-does-what) and
[Troubleshooting](docs/troubleshooting.md#when-nexkit-waits-for-a-person).

- `autopilot.scope: null` takes every open issue (#143). Issues for CI failures come
  first, then flaky-run issues, then each open milestone in order, then issues without a
  milestone. A blocker in another milestone is waited for, not "outside the scope". Each
  finished milestone gets one done notice, posted from state. Issues for CI failures get
  no milestone under `null`. The `label` scope is removed.
- A pull request whose failing checks and tests also fail on the default branch, for an
  open CI issue, waits as `ci_waiting` instead of spending fix rounds (#144). When the
  branch passes again or the issue closes, it gets one fix round that merges the base
  branch first.
- Lost commands, stuck *running* comments and finished after-merge runs are handled
  within minutes, not at the hourly schedule (#148). A new `finish` job, a
  `workflow_run` trigger and a `nexkit-sweep` job at the end of each after-merge
  workflow start the sweep. The new `autopilot.lost_after_minutes` (default 30) bounds a
  dispatch that never ran.
- Sweeps start the conflict round of every conflicting pull request with nothing
  running, also with autopilot off (#149). A round held back while another ran was not
  released when that round stopped without a merge.
- Autopilot plans once more after a too-large plan without parts, and after a stopped
  `/nexkit go` once a collaborator commented or a blocker closed (#150).
- A pull request waiting to merge gets an automatic fix round when a required check
  fails, also at the first merge attempt, and `/nexkit review` for a new commit (#151).
- The `request` skill marks only real prerequisites, gives each mark a reason line,
  asks for a test that finds every case, and gives a readiness verdict before work is
  broken down (#145).
- How it works, Configuration and Troubleshooting say who does what, how to change a
  plan, how to review a pull request, how to write profiles, how to upgrade, and what a
  person does at each stop (#146).
- A new `drive` skill runs one pass of a scheduled agent that plays the person at
  autopilot's stops, within limits the repository sets (#147).

### Upgrade

- **Remove the label scope.** A configuration with `"scope": "label"` or a label name
  in `autopilot.label` fails. Set `autopilot.scope` to `null` or `"milestone"` and
  remove `autopilot.label`; `"label": null` is still accepted. See
  [Label scope removed in 5.0](docs/configuration.md#label-scope-removed-in-50).
- **With autopilot and `merge.after_workflows`:**
  - add `"workflow_run"` to the event list in the `nexkit` job's `if:`;
  - add a `workflow_run` trigger that names each after-merge workflow, with
    `types: [completed]` and the default branch;
  - end each after-merge workflow with the `nexkit-sweep` job, which needs
    `actions: write`.

  `nexkit init --after-workflow <file>` prints both, and `nexkit doctor` checks them.
  See [Autopilot](docs/configuration.md#autopilot).
- **Remove `labeled`** from the `issues:` trigger types, as `nexkit init` now writes
  them.
- On the first sweep, every finished milestone that is still open gets one done notice.

## 4.7.0

Fewer rounds that end with a person doing what NexKit could have done itself. See
[How it works](docs/how-it-works.md#one-run-at-a-time) and
[Failure handling](docs/how-it-works.md#failure-handling).

- A pull request runs one NexKit round at a time (#138). A conflict round no longer
  starts while the `/nexkit go` run that opened the pull request still checks, reviews
  and merges it; when that round ends and the pull request conflicts, it starts the
  conflict round itself. A person's command or *Request changes* review on the pull
  request meanwhile gets a reply to post it again once the round ends. A merge refused
  because the head branch was modified starts `/nexkit review` on the new head, as
  `head_moved`, instead of waiting for a person. The `route` job reads workflow runs
  (`actions: read`), which the caller workflow already grants.
- An automatic fix round after failing checks whose agent changes nothing and names a
  cause outside the code, such as a package registry that failed, runs the checks and
  the review once more on the same commit, within the same automatic round (#139). The
  fix result's new `cause_outside` says so. When they still fail, the round ends as
  `recheck_failed` and waits for a person. An empty patch for any other reason stays an
  error, and both now give the agent's finding in the comment and the mention.
- A round that finds no change is needed closes the issue (#140). The implement result's
  new `no_change` holds the finding and its evidence. When the issue, its plan or the
  discussion says to stop without a change in that case, NexKit opens no pull request
  and closes the issue as completed with the finding, as `no_change`. Otherwise the
  round blocks with closing as its one recommended answer, and autopilot, with
  `autopilot.answer: "recommended"`, closes the issue instead of starting `/nexkit go`
  again.
- Issues for CI failures get one plain title form that keeps the whole failing name
  (#137): what fails, where, and "fails at times on main", or "fails on main" when the
  branch is red, with names in double quotes and no backticks. A test is named by the
  last segment of its annotation's title and its file name. Issues opened with an older
  title keep getting their records. See
  [Autopilot](docs/configuration.md#autopilot).

## 4.6.1

- A round's evidence from CI runs takes the runs the issue records again, also after many
  NexKit rounds (#134). The run-log links in NexKit's own comments counted as runs the
  issue names, so after a few rounds they filled the five places and the failed CI runs
  that the issue linked were never downloaded. Links in comments by bots no longer count,
  and runs of NexKit's own workflow are skipped wherever they are linked, without taking a
  place. See [Evidence from CI runs](docs/configuration.md#evidence-from-ci-runs).

## 4.6.0

Autopilot carries each issue in scope on by itself, or waits for a person with a reason,
and nothing in between. See [Autopilot](docs/how-it-works.md#autopilot) and
[Failure handling](docs/how-it-works.md#failure-handling).

- Autopilot answers a plan's or a blocked round's questions once in a row (#125): when
  the plan or round that its answers started asks again, and no person commented on the
  issue or its pull request since, it waits for a person. The prompts recommend only an
  option that a change to the plan or the code carries out, and a diagnosis round adds
  logging or narrows a test itself before it asks a person.
- A fix or conflict round checks its merge of the base branch before the agent runs
  (#126). Without a push token that may change workflow files, a merge that only brings
  a moved base branch with workflow changes is left out, and the round fixes the branch
  as it is; a merge needed for a conflict stops the round before its agent, as
  `needs_merge`. Neither counts against `fix.max_auto_rounds` or `conflicts.max_rounds`,
  and no further conflict round starts until a person merged.
- An issue whose pull request needs a person waits for that person and leaves its place
  in `autopilot.max_parallel` to the other issues (#129). Every issue that waits for a
  person is listed under *Needs a person* in `nexkit status` with the same reason, and a
  sweep mentions `notify` once for it. After a fix round ran out of time, a revised plan
  that does not split the issue is followed by a fix round on the pull request. A
  blocker outside the scope, and a parent issue whose sub-issues are all closed, wait for
  a person. `nexkit doctor` says when autopilot is on and `notify` is empty, and
  `nexkit init --notify LOGIN` sets it. See [Mentions](docs/configuration.md#mentions).
- A command autopilot started that has not run after six hours starts once more, with
  the same note, then waits for a person (#130). A run comment that still says running
  after its workflow run ended is marked as ended without a report, its pending statuses
  become errors, and a run NexKit started itself starts once more. A pause NexKit will
  not resume, a continued run whose new run never started, and a round whose next round
  never ran wait for a person.
- A run that stopped on a transient error, before it published anything, runs once more
  with the same note, shown as `(retry)` (#127): an overloaded or failing API, a lost
  connection, a CLI that exited before the model answered, a job that failed as a whole,
  a failed setup, a review without a result, and an automatic fix round whose branch
  moved meanwhile. A second such stop waits for a person, and its comment shows both
  errors. The retry counts against no automatic round limit.
- An automatic merge that GitHub refuses because the base branch was modified meanwhile
  is tried again, three times in all (#128). One refused until required checks pass ends
  the round as `merge_waiting` for an issue in autopilot's scope, and the next sweeps
  merge it once they pass; a branch that branch protection wants up to date is updated
  on GitHub and reviewed again, within `conflicts.max_rounds`. Other refusals wait for a
  person, as before.
- Implement and fix rounds get the evidence of the CI runs their issue names (#124):
  runs that NexKit's bug and flaky-run issues record, and links to runs in the issue and
  collaborators' comments. Before the agent runs, the agent job downloads the end of
  each failed job's log, its annotations, and the artifacts that the new
  `evidence.artifacts` lists, to a folder outside the working tree, redacted, at most
  50 MB per round, and the prompt names each file. The `bug` issues that autopilot opens
  for a failing default branch list each failed job's annotations and the end of its
  log. `nexkit init --evidence-artifact NAME` sets the setting. See
  [Evidence from CI runs](docs/configuration.md#evidence-from-ci-runs).
- `tests/test_scenarios.py` plays autopilot over many rounds and checks, after every
  sweep, that each issue is carried on or waits for a person, listed and mentioned (#131).
- The `maintain` job asks for `contents: write`, to merge a pull request whose required
  checks passed since, and `statuses: write`; the `agent` job asks for `checks: read`.
  The workflow `nexkit init` writes has granted all three since 4.4.0.

## 4.5.0

- The review gives each acceptance criterion a status of met, unmet or unverifiable, in
  place of met or not (#119). An unmet criterion counts as changes requested, whatever the
  verdict: `nexkit/review` fails, and the criterion goes to the next automatic fix round
  as a blocking finding. An approved round with an unverifiable criterion, one that the
  diff, its tests and the check results show neither way, never merges by itself, even
  with `merge.auto` on. `nexkit/review` stays green, the round's comment lists the
  criteria a person confirms before merging, and `notify` mentions its people. The review
  marks them ✅, ❌ and ❔. A review from before this keeps its verdict. See
  [How it works](docs/how-it-works.md#stages).
- Plans write only acceptance criteria that the review can verify: a test in the change,
  or the result of a project check (#120). Steps only the implementing agent can run, such
  as running a test several times or putting the cause back, go to the implementation
  notes. For a failure that happens only at times, the plan prefers a test that
  reproduces the cause on every run, and names under its risks a behaviour that nothing
  can show.
- The description of a pull request NexKit opens says who merges it: NexKit with
  `merge.auto` on, a person with it off.
- A pull request NexKit opens gets the labels and milestone of its issue (#121), so it
  shows in the milestone's view and in the issue's label filters.

## 4.4.0

- Each failure of a flaky run on the default branch gets its own `bug` issue, titled by
  the failure, instead of one issue per workflow (#115). The error annotations of the
  failed jobs name the failures: a test reporter's title, such as the test's name, else
  the file and line. The runner's own "Process completed with exit code" names nothing,
  and a job without such an annotation is named by the job and its first failed step. A
  later run with the same failure adds a comment to its open issue, or opens a new issue
  that links the closed one. A run whose failures would open more than five issues
  records those on one issue for the run. An issue from 4.3.0 keeps its records and gets
  no new ones. See [Autopilot](docs/configuration.md#autopilot).
- Autopilot's check of `merge.after_workflows` counts only runs of the default branch
  itself (#117). Runs of pull requests, including those from a fork whose head branch has
  the default branch's name, no longer lead to a re-run, a `bug` issue or a flaky-run
  record.
- `nexkit doctor` reports a workflow that does not give the pipeline a permission that
  its jobs ask for, as `nexkit init` writes them. GitHub starts no run of such a workflow.
  See [Troubleshooting](docs/troubleshooting.md#setup).

### Upgrade

- **Add `checks: read`** to the `permissions:` of `.github/workflows/nexkit.yml`, as
  `nexkit init` writes it. The `maintain` job reads the annotations of failed jobs with
  it. Without it, GitHub starts no run of the workflow, autopilot or not:

  ```yaml
  permissions:
    contents: write
    issues: write
    pull-requests: write
    statuses: write
    actions: write
    checks: read
  ```

## 4.3.0

- A check can be marked `"slow": true` (#103). The implement and fix prompts list slow
  checks apart, as checks NexKit runs after the round, and ask the agent to run only the
  tests in them that cover its change or that failed, as narrowly as the repository's
  instructions allow. NexKit's own checks still run every check in full. Without a slow
  check, the prompts are as before. See [Slow checks](docs/configuration.md#slow-checks).
- A check can name the files or folders where it writes its results, such as traces,
  screenshots and logs: `"results": ["test-results"]` (#101). When the check fails, the
  round's `nexkit-checks` artifact keeps them, text files redacted, at most 50 MB per
  round. The next fix round's `agent` job downloads them to a folder outside the working
  tree, and the prompt asks the agent to read them before it runs anything. See
  [Result files of failing checks](docs/configuration.md#result-files-of-failing-checks).
- Every fix prompt lists the pull request's earlier fix rounds: the note, the summary,
  the cause and the checks that still failed after each (#102). When a check fails the
  same way before and after a fix round, the next automatic round is a diagnosis round,
  shown as `fix (auto, diagnosis)`: the agent names the cause, with evidence, in the new
  `cause` field before it changes code, then fixes it. A diagnosis that changes code
  without a cause is rejected; one that finds no cause and changes nothing ends as
  `blocked` with a question for a person. See
  [Failure handling](docs/how-it-works.md#failure-handling).
- `nexkit init` sets every field of a check: `--check-timeout NAME=MINUTES`,
  `--check-slow NAME` and `--check-results NAME=PATH` name a check from `--check` (#111).
- A part of a split issue inherits its parent's time-outs (#104): once an issue above it
  asked for a split, a part whose agent runs out of time waits for a person instead of
  splitting again. A part titled like its parent is not created, and the plan is asked
  for once more. Parts go at most three levels deep. After a time-out, the plan says why
  the round did not finish, and a failure whose cause was not found makes the first part a
  diagnosis. See [Autopilot](docs/how-it-works.md#autopilot).
- Autopilot's check of `merge.after_workflows` on the default branch looks at every
  attempt of the recent runs, not only the latest (#105). A run that passed only when run
  again, and an older failed run that a newer run overtook, are recorded on one `bug`
  issue per workflow for flaky runs, planned right after the issues for a failing default
  branch. A later attempt that passes after a `bug` issue was opened says so there. Each
  run and attempt is recorded once.
- With `autopilot.enabled` or `conflicts.auto_resolve` and no
  `publish.push_token_secret`, `nexkit doctor` says that a round merging changes to
  `.github/workflows/` from the base branch waits for a person, and which token to add
  (#113). Doctor still passes. See [Secrets](docs/configuration.md#secrets).

## 4.2.0

- An automatic fix round started after failing checks merges the base branch first
  whenever the base branch has commits the pull request lacks, conflicts or not (#97). A
  failure that the base branch already fixed, such as a flaky test, then costs no agent
  change: the prompt says that the round merged the base branch and asks the agent to fix
  only what still fails, and when it changes nothing, the merge is published alone and
  the next checks run on it. When the base branch has not moved, nothing changes. Rounds
  that a person starts with `/nexkit fix`, and automatic rounds started only by review
  findings while the checks passed, still merge the base branch only on a conflict. See
  [Failing checks the base branch fixed](docs/how-it-works.md#failing-checks-the-base-branch-fixed).
- With `conflicts.auto_resolve`, an automatic merge refused because of a conflict starts
  its conflict round at once (#96). The round that tried the merge counted itself as a
  running round and skipped the pull request, which then waited for a person or the
  hourly schedule. The limits stay: one round per base commit, at most
  `conflicts.max_rounds`.

## 4.1.0

- **Autopilot** works through the open issues in scope by itself (#86, #87, #88, #89):
  with `"autopilot": {"enabled": true}`, it plans each ready issue, starts `/nexkit go` on
  a plan that needs nobody, splits a plan that is too large into sub-issues, and moves on
  when an issue closes. It stops where a person is needed. The scope is the earliest open
  milestone, or the issues with `autopilot.label`; an issue is ready when no issue that
  blocks it is open. With `answer: "recommended"`, it answers questions that all have a
  recommended option. With `merge.after_workflows`, a failure of those workflows on the
  default branch is re-run once, then gets a `bug` issue that is planned first. Sweeps run
  in the `maintain` job, without an agent or a repository checkout, after every NexKit
  run, on issue and milestone events and on the hourly schedule. Autopilot is off by
  default. See [Autopilot](docs/configuration.md#autopilot).
- Plan questions, and questions of a `blocked` round, carry their options and the one
  NexKit recommends; the plan comment marks it `(recommended)` (#88, #94). Each part of a
  suggested split names the earlier parts it needs, shown as "(after 1 and 2)", and
  autopilot records them as GitHub *blocked by* relationships, so parts that do not need
  each other run at the same time (#91).
- The `request` skill writes a split as a parent issue with sub-issues, *blocked by*
  relationships only for real prerequisites, and the milestone or label of autopilot's
  scope (#92).
- Setup and checks get `NEXKIT_VERIFIED_SHA`: the head of the latest earlier round of the
  pull request whose checks all passed, unset when there is none (#82). A check can diff
  against it to skip work that later rounds did not touch. See
  [Skipping work that a change cannot affect](docs/configuration.md#skipping-work-that-a-change-cannot-affect).
  Round markers now count only at the end of a NexKit comment, so agent output quoted in
  a comment cannot pose as a round whose checks passed.
- A review survives diffs that are not valid UTF-8 (#81): invalid bytes become U+FFFD. A
  stage that stops on an unexpected exception says so, as
  `NexKit stopped on <Type>: <message>` in the round's comment and the `nexkit/review`
  status, instead of "the review job left no result".
- `nexkit status` shows what the next autopilot sweep does, and `nexkit doctor` checks
  autopilot's triggers and concurrency group when it is on.
- The documentation is reorganized: migration notes are under
  [Upgrading from earlier releases](docs/configuration.md#upgrading-from-earlier-releases),
  and [Troubleshooting](docs/troubleshooting.md) is grouped by topic.

### Upgrade

- **To use autopilot**, give `.github/workflows/nexkit.yml` the triggers and the
  concurrency group that `nexkit init` writes, then turn it on in `.nexkit/config.json`.
  The workflow needs:

  ```yaml
  issues:
    types: [closed, opened, reopened, labeled, milestoned]
  milestone:
    types: [closed]
  ```

  `milestone` in the job's `if:` list of events, and the group:

  ```yaml
  group: nexkit-${{ (github.event_name == 'milestone' || (github.event_name == 'issues' && github.event.action != 'closed')) && 'autopilot' || github.event.issue.number || github.event.pull_request.number || inputs.number || github.event_name }}
  ```

  Without autopilot, the workflow can stay as it is.

## 4.0.0

- **Breaking:** NexKit supports and tests one runtime, Claude Code. The `codex` runtime
  and the `azure-openai` provider are removed: Codex on Azure AI Foundry hit token rate
  limits and authentication errors in practice, and it could not be smoke-tested. A
  configuration that still declares a Codex agent is rejected with what to do. Agents stay
  as they are: declare as many as you need, each with its own secrets, chosen per stage
  and profile, with fallbacks; a runtime can be added again as a module in
  `nexkit/runtimes/` with its own smoke test. See
  [Codex removed in 4.0](docs/configuration.md#codex-removed-in-40).
- A review that does not complete says why, in the round's comment, the issue's run
  comment and the `nexkit/review` status (#74). An authentication error points to
  [Troubleshooting](docs/troubleshooting.md) instead of suggesting `/nexkit review`, which
  would stop the same way.
- Claude Code keeps a result that it accepted even when the model writes more afterwards,
  instead of ending with "finished without the required structured result" (#75).
  Background tasks are turned off, and the implement and fix prompts say to run commands
  in the foreground: a check left running in the background used to end the run without
  a result. A run that still ends that way says so.
- An implement round publishes when the base branch changed files under
  `.github/workflows/` while the agent worked (#76). Pushing with the Actions token, the
  pull request then starts at the base branch's tip instead of the commit the agent
  started from; if the change does not apply there, the round says to run `/nexkit go`
  again instead of showing git's error.
- Every comment and summary names each stage's agent and model the same way (#78), for
  example "**Agents:** plan `claude` (`claude-opus-5-5`) · implement `claude`
  (`claude-sonnet-5-5`) · review `claude` (`claude-fable-5-1`)": the run comment, the
  plan comment's profile line and the job summary, including fallbacks and pauses.

### Upgrade

- **Remove Codex agents** from `.nexkit/config.json`, if any: delete each agent with
  `"runtime": "codex"` from `agents`, and give the stages and profiles that chose it a
  Claude agent and model, or drop `agent` there to use the default. For example:

  ```json
  "review": {"agent": "claude", "model": "claude-opus-5-5"}
  ```

  NexKit 4.0.0 no longer reads the Azure secrets; delete them when nothing else uses
  them. See [Codex removed in 4.0](docs/configuration.md#codex-removed-in-40).

## 3.2.0

- `nexkit doctor` reports a problem when the `uses:` ref and `nexkit_ref` in
  `.github/workflows/nexkit.yml` differ, or `nexkit_ref` is missing: the jobs check out
  NexKit's code at `nexkit_ref`, so they would run another release's code than the
  pipeline (#69). See [Troubleshooting](docs/troubleshooting.md).
- `nexkit doctor` mentions a NexKit release newer than the pinned tag, with a link to its
  notes. Staying on a release is a choice, so this is a ✓ line and doctor still passes.
- Release notes always end with the upgrade steps and the install commands again (#68).
  They are printed by `scripts/release_notes.py` from this changelog; the 3.0.0 entry now
  lists its upgrade steps.

## 3.1.0

- Runs show tokens the same way for every runtime, and no cost (#65). Every runtime
  reports `input` (cached input included), `cached` and `output` (reasoning included);
  Claude Code now reports its tokens too, over every model the session used. Cost and
  turns are no longer shown: Codex reports no cost, a subscription's cost is not what you
  pay, and a Codex turn is not a Claude Code turn. `max_budget_usd` is still a limit. The
  run summary is `Result | Duration | Tokens` (and `Verdict` for a review), and a round's
  comment is `Commit | Checks | AI review | Tokens`.
- A total is shown only when every run in it has a count: a round whose review reports no
  tokens shows `N/A`, not the implement stage's tokens as the whole. A table cell with no
  data shows `N/A` instead of `-`. The plan no longer adds triage's numbers to its own;
  triage has its own run summary.
- The plan comment names the agent and model of every stage, like the run comment's
  **Agents:** line, for example "**Profile: standard**: plan `claude` (`opus`) · implement
  `claude` (`sonnet`) · review `astra` (`gpt-6-astra`)".

## 3.0.0

- **Breaking:** every agent is declared in the new `agents` key, with the names of the
  secrets it uses, so the configuration names every secret NexKit reads. There is no
  built-in Claude agent any more, and a configuration without `agents` is rejected with
  the block to add. A `NEXKIT_PUSH_TOKEN` secret is used only when
  `publish.push_token_secret` names it (default `null`: the Actions token). **Upgrade:**
  see [Agents are declared](docs/configuration.md#agents-are-declared); `nexkit doctor`
  warns about a push token secret the configuration does not name.
- An agent is a runtime (the CLI) and a provider (where the model is served). `agent`
  chooses one at the top level, for a stage or in a profile, and layers like `model`;
  wherever `agent` is set, `model` is set next to it. Each runtime checks the settings of
  the stages it runs, such as an effort it does not know. See
  [Agents](docs/configuration.md#agents).
- New runtime `codex` with the provider `azure-openai`, for OpenAI models deployed on
  Azure AI Foundry. The endpoint and each deployment's key live in secrets, never in the
  configuration. Codex has no spending limit, so it rejects `max_budget_usd`, and the run
  summary shows its tokens instead of a cost. See
  [OpenAI models on Azure AI Foundry](docs/configuration.md#openai-models-on-azure-ai-foundry).
- Secrets can have any name except those starting with `GITHUB_` or `NEXKIT_`. Each job
  receives only the secrets of the agents its stages use, and each agent's process only
  its own; `setup` and check commands no longer see an agent credential. **Upgrade:**
  pass `secrets: inherit` to the pipeline in `.github/workflows/nexkit.yml`, as
  `nexkit init` writes it. A workflow that passes `CLAUDE_CODE_OAUTH_TOKEN` or
  `ANTHROPIC_API_KEY` one by one still works for agents that use those names. `nexkit
  doctor` checks, for each agent the configuration uses, that its secret is set and
  passed.
- New `fallback` key on an agent: other agents of the same runtime that take over when it
  stops at a usage limit, such as an Anthropic API key behind a Claude subscription.
  Errors, timeouts and `blocked` never move to a fallback. A stage always starts on its own
  agent; implement and fix restart from a clean checkout. When every agent is at its
  limit, the run pauses until the earliest reset. The run summary and the run comments
  name the agent of each stage. See [Fallback agents](docs/configuration.md#fallback-agents).
- Paused runs resume within about ten minutes of the reset instead of whenever GitHub runs
  the hourly schedule. When the reset is at most `usage_limit.wait_minutes` away (new key,
  default 330, 0 to turn it off), NexKit starts a run that waits for it; it uses no agent
  and no repository code, but holds a runner (billed minutes on private repositories). A
  run whose command carried on now shows ⏭️ `continued` instead of staying ⏸️.
- Only the `claude-code` runtime reports usage limits, so only its runs pause or fall back;
  an Azure rate or quota error ends a Codex run as an error.
- A structured result that does not fit its stage's schema is now an error, checked by
  NexKit before anything is published.
- The docs, the setup skill and the CLI's own text describe agents in general rather than
  Claude only. `nexkit init` names the secret to set next, and
  [Troubleshooting](docs/troubleshooting.md) covers the configuration errors that are new
  in this release.

### Upgrade

- In `.github/workflows/nexkit.yml`, replace the `secrets:` block that passes
  `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY` and `NEXKIT_PUSH_TOKEN` one by one with
  `secrets: inherit`.
- **Declare your agent** in `.nexkit/config.json`: NexKit 3.0.0 rejects a configuration
  without `agents`. For a Claude subscription:

  ```json
  "agents": {
    "claude": {"runtime": "claude-code", "provider": "anthropic", "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN"}
  }
  ```

  With an Anthropic API key, write `"api_key_secret": "ANTHROPIC_API_KEY"` instead of
  `oauth_token_secret`. See [Agents are declared](docs/configuration.md#agents-are-declared).
- If you set a `NEXKIT_PUSH_TOKEN` secret, add
  `"publish": {"push_token_secret": "NEXKIT_PUSH_TOKEN"}`. Without it, NexKit pushes with
  the Actions token. `nexkit doctor` warns about a push token secret the configuration
  does not name.

## 2.1.0

- New `cache` key (default `[]`): caches to restore before `setup`, so the agent job (for
  `go` and fix rounds) and `verify` stop installing toolchains and dependencies from scratch
  in every round. Each entry has a `name`, the `paths` to restore (outside the repository,
  such as `~/.npm` or `~/.gradle/caches`) and the `key_files` whose contents decide the key
  `nexkit-<runner.os>-<name>-<hash>`; an older cache with the same prefix is used when the
  key has none. NexKit only restores: both jobs run code the agent wrote, so a cache they
  saved would reach every later run on the base branch. The repository's own workflow on
  the base branch saves the caches; see
  [Caches](docs/configuration.md#caches) for the key format and an `actions/cache` step
  that matches it. A missing or failed cache never fails a run, and the job log lists each
  entry as restored, restored from an older key, or missed.

## 2.0.0

- **Breaking:** the settings for what NexKit does by itself are grouped by feature.
  `max_auto_fixes` is now `fix.max_auto_rounds`, `auto_merge` is now `merge.auto`, and
  `after_merge_workflows` is now `merge.after_workflows`. A configuration with the old
  keys is rejected with a message that names the new ones; see
  [Keys renamed in this release](docs/configuration.md#keys-renamed-in-20).
- Values that were fixed in the code can now be configured: `limits.setup_timeout_minutes`
  (default 30) for each `setup` command, and `limits.max_patch_mb` (default 5) for the
  largest change a round may publish. The job timeouts allow for the setup timeout.
- After an automatic merge, NexKit closes the issue the pull request implements, as
  GitHub does when a person merges. GitHub left it open after a merge with the Actions
  token. NexKit comments a link to the pull request and the merge commit on the issue; an
  issue that is already closed stays as it is, and a failure to close it is reported in
  the round's comment without undoing the merge.
- New `close_parent_issues` key (default `false`): when the last open sub-issue of an
  issue closes, NexKit closes the parent as completed and lists how each sub-issue closed.
  When every sub-issue was closed as not planned, the parent stays open with a note for a
  person. NexKit then checks the parent's own parent. It works whether a person or NexKit
  merged the work. A new `maintain` job does this without an agent or a repository
  checkout. **Upgrade:** add `issues: {types: [closed]}` to the triggers in
  `.github/workflows/nexkit.yml` and `github.event_name == 'issues'` to the job's `if`, as
  `nexkit init` writes them; `nexkit doctor` warns when the setting is on and the trigger
  is missing.
- A run that stops at the Claude account's usage limit is paused instead of failed. Its
  comment shows ⏸️, the reset time and when NexKit runs the command again;
  `nexkit/checks` and `nexkit/review` stay pending. After the reset, NexKit runs the same
  command again, once, with the same note (a review that stopped after its commit was
  published resumes as `/nexkit review`). A resumed round does not count toward
  `fix.max_auto_rounds`, and a new command replaces a paused one. The comment used to blame
  the stage, for example "The AI review did not complete". New keys:
  `usage_limit.resume` (default `true`) turns the resume off, and
  `usage_limit.retry_minutes` (default 60) sets when to try again if the reset time is
  unknown; a run resumed that way that stops again waits for a person. **Upgrade:** add the
  hourly `schedule` trigger to `.github/workflows/nexkit.yml`, add `schedule` to the
  events in the job's `if`, and add `|| github.event_name` to its concurrency group, as
  `nexkit init` writes them; `nexkit doctor` warns when the trigger is missing.
- New `conflicts.auto_resolve` key (default `false`): when the base branch moves, NexKit
  starts an automatic fix round, `fix (auto, conflicts)`, for each of its open pull
  requests that now conflicts, with the note to merge the base branch and keep both sides.
  NexKit's own merges, pushes to the default branch and the hourly schedule start the
  check, and an automatic merge refused because of a conflict starts the round too. A
  conflict that needs a choice still ends as `blocked`. Each pull request gets at most
  `conflicts.max_rounds` such rounds (default 3), apart from `fix.max_auto_rounds`, one
  per base commit, and none while a round is running on it; a round whose branch no longer conflicts ends without running Claude.
  **Upgrade:** add `push: {branches: [<default branch>]}` to the triggers and `push` to
  the events in the job's `if`, as `nexkit init` writes them; `nexkit doctor` warns when
  the trigger misses the default branch.
- New `notify` key (default `[]`): GitHub logins that NexKit mentions when a run ends in a
  state that needs a person, such as a plan with questions, a blocked or failed run, no
  automatic fix rounds left, a pull request ready for a person while `merge.auto` is off,
  or a refused automatic merge. The choice follows the run's outcome only. The mention is
  one line in a new comment right after the run's comment, because GitHub does not notify
  for mentions added by an edit. An automatic merge that GitHub refuses now ends as
  `merge_refused` instead of `ready`. `nexkit doctor` warns about a listed login without
  write access.
- New local command `nexkit status [--json]`: one line per open issue NexKit worked on
  (planning, planned with the plan's link and profile, implementing, paused, failed) and
  per open NexKit pull request (running with its round, ready, blocked, failing,
  conflicting, merge refused, paused, failed), each with the link to its last round; the
  pull requests NexKit merged recently, newest first by merge time, with the state of each
  `merge.after_workflows` run; and a last section with only the items that need a person,
  and why. States come from NexKit's markers, which now also record each run's outcome,
  the reason a person is needed and the started after-merge runs. It reads GitHub with
  the `gh` login or `GITHUB_TOKEN` and changes nothing.

## 1.10.0

- Checks can tell which files a pull request changed, so a slow check can skip work that
  the change cannot affect. Setup and check commands get `NEXKIT_BASE_SHA`, the merge
  base of the commit being checked and the base branch, in the `verify` job and when
  Claude runs the checks. `verify` now checks out the full history (with its read-only
  token, as before), so this works in private repositories too. When the base is unknown
  the variable is unset and the log says so: run everything then. See
  [Configuration](docs/configuration.md#skipping-work-that-a-change-cannot-affect).

## 1.9.0

- `auto_merge: true` can now merge. The `report` job merges with the default Actions
  token, which needs `contents: write`; it had only read access, so every automatic merge
  was refused. Branch protection still applies: a refused merge is explained in the
  round's comment, as before.
- New `after_merge_workflows` key (default `[]`): workflow files, such as `["ci.yml"]`,
  that NexKit starts on the base branch with `workflow_dispatch` after it merges. GitHub
  starts no `push` workflow for a merge made with the Actions token, so the base branch's
  CI did not run after an automatic merge. The round's comment links each started
  workflow or says why a start failed; a failed start does not undo the merge.
- `nexkit doctor` warns when a workflow in `after_merge_workflows` is missing or has no
  `workflow_dispatch` trigger.

## 1.8.0

- A re-plan revises the latest plan instead of starting over. The plan agent gets the
  latest plan and the discussion since it, keeps what nothing asks to change, and applies
  what is asked. The plan comment's *Since the last plan* section lists what changed. A
  note such as `/nexkit plan from scratch` plans again without the latest plan's choices.
- A plain comment no longer cancels a waiting `/nexkit` command: `nexkit init` sets
  `concurrency` on the `nexkit` job. In repositories set up earlier, move that block in
  `.github/workflows/nexkit.yml` into the job; `nexkit doctor` reports it.

## 1.7.0

- Profiles choose the models for each issue. A repository can define `profiles` in
  `.nexkit/config.json`, each with a `when` text that says which issues belong in it and
  the same stage settings as `stages`. At the start of `/nexkit plan`, a triage step, one
  Claude call without tools, reads the issue and its discussion and chooses a profile. The
  plan runs on that profile's settings, and implement, fix and review rounds use the
  profile of the latest plan. A collaborator changes the profile with a comment and a
  re-plan, for example `/nexkit plan Use the hard profile`. A re-plan keeps the profile
  unless a collaborator asks for another one.
- The plan comment shows the profile, its models and why it was chosen. When triage
  fails, the plan runs on the previous plan's profile or on `default_profile`, and says
  so. A round whose plan names a profile that is no longer configured stops and asks for
  a re-plan.
- A configuration without `profiles` works as before.

## 1.6.0

- The review sees why an implementation leaves the plan. Its prompt now has the
  collaborators' discussion on the issue and the pull request, including notes on
  `/nexkit` commands, and the *Outside the plan* section of the pull request description.
  A change a collaborator asked for after the plan, for example while approving it, is no
  longer blocked as a deviation, so an automatic fix round no longer reverts it.

## 1.5.1

- An implement round no longer fails when the base branch moves while the agent works.
  `publish` opens the pull request on the base commit the agent started from, so the
  patch always applies; the pull request may then be behind its base branch, and
  `/nexkit fix` brings it up to date. When that commit is no longer on the base branch,
  for example after a force push, publish stops with a clear message instead of a
  `git apply` error.

## 1.5.0

- 🛑 marks only blocking findings. In a follow-up review, a suggestion that is still open
  shows as "💡 Suggestion, still open" instead of "🛑 unresolved", and a blocking finding
  that is still open shows as "🛑 Blocking, unresolved". The review result has a new
  `severity` field for each previous finding, copied from the previous review.
- `/nexkit fix` resolves conflicts with the base branch. When the pull request no longer
  merges cleanly, the fix round merges the base branch and the agent resolves the
  conflicts, together with any other feedback. NexKit pushes a merge commit whose parents
  are the branch head and the exact base commit merged, never with force. The round's
  comment says that the base branch was merged and lists the files that had conflicts.
- A conflict that needs a choice the plan, the issue and the feedback do not settle ends
  the round as `blocked`. The round's comment lists each open conflict with what each side
  changed and the question to answer; `/nexkit fix <your decision>` answers it. The fix
  result has a new `open_conflicts` field.
- The review after a merge gets the conflicted files and what each side changed in them,
  and checks that both sides survived. Its "changes since the last review" diff leaves out
  the changes the merge brought from the base branch.
- The protected-path check ignores changes that the base branch brings through a merge.
  Conflicts in protected paths stop the round before Claude runs. A merge that brings
  workflow changes stops with a clear message when only the default Actions token can
  push.
- The `agent` job checks out the full history for fix rounds.

## 1.4.0

- Plans, reviews and pull request descriptions are written for people. Every prompt has
  the same writing guide: plain English, short sentences, one idea per bullet, and
  behaviour before class and file names.
- Plan comments show *What changes*, *Decisions to check*, *Risks and limits* and
  *Acceptance criteria*, and keep the detail for the implementing agent in a collapsed
  *Implementation notes* list. The plan result has the fields `changes`, `decisions`,
  `risks` and `implementation_notes` instead of `approach`. The implementing agent still
  receives the whole comment.
- Reviews list the findings first, blocking ones before suggestions, then one line per
  acceptance criterion with ✅ or ❌ and the test that covers it. The evidence is collapsed.
  Review criteria have a new `test` field.
- Pull request descriptions have a fixed order: *Summary*, *What changed*, *How it is
  tested*, then *Outside the plan* and *Notes for the reviewer* when needed. The implement
  result has the fields `changes`, `testing`, `outside_plan` and `reviewer_notes`.

## 1.3.1

- The run summary table has a header with the column names (`Result`, `Turns`,
  `Duration`, `Cost`, and `Verdict` for reviews) and one row of values, instead of an
  empty first row.
- `report` downloads only the artifacts of the stages that ran, so skipped stages no
  longer add *Artifact not found* error annotations. `verify` uploads `nexkit-checks` even
  when `nexkit checks` fails, so a missing-artifact error on `report` now always means a
  stage stopped before its upload.

## 1.3.0

- Secrets are redacted from everything NexKit prints or stores from an agent session: the
  Actions log, transcripts, `result.json`, the run summary and `setup` output in the
  agent job. Redacted: values of Claude and GitHub credentials and of environment
  variables named like secrets, known token shapes (Anthropic, GitHub, JWT, bearer
  headers, PEM private keys) and passwords in connection strings. Git SHAs, UUIDs and
  hashes are kept.
- New `transcript` setting (default `true`): `false` stops writing transcripts into the
  `nexkit-agent` and `nexkit-review` artifacts.
- The agent and review logs show each tool call as a collapsible group, titled with the
  elapsed time and turn, holding its input, whether it failed and its output (first and
  last 20 lines, at most 4,000 characters). Failed tool calls add a warning annotation.
  Tool output is printed with workflow commands stopped, so it cannot set outputs, add
  masks or create annotations. `log.tool_output: "none"` keeps the one-line log.
- The agent and review jobs write a run summary: result, turns, duration, cost, files
  changed, commands run and, for reviews, the verdict and findings.
- The artifacts contain a readable `transcript.md` next to `transcript.jsonl`.

## 1.2.0

- Every run gets its own NexKit comment, posted when it starts, right after the command
  or review that started it: one per `plan` or `go` run on an issue, one per round on a
  pull request. `report` finds the comment by a hidden marker that holds the run URL and
  edits it with the outcome, or posts a new one if it was deleted. Earlier runs' comments
  are no longer edited.
- A round's comment shows its commit, checks, AI review, cost and the next step, which
  was a separate comment before. The pull request state stays in one state comment,
  edited in place, that no longer has a rounds table.
- Status comments from 1.1.0 are left as they are. NexKit reads the state of a 1.1.0 pull
  request and continues it in a new state comment.

## 1.1.0

- Every accepted command gets 👀, on pull requests too: `route` now has
  `pull-requests: write`. A failed reaction is logged instead of ignored.
- Runs are visible while they run. A command on an issue gets one NexKit status comment,
  edited in place, with a link to the run and then its outcome. A pull request round
  appears in the status comment as running, with the run link, and `nexkit/checks` and
  `nexkit/review` turn `pending` on the current commit.
- The command comment gets 🚀 when the run finishes its work and 😕 when it stops on an
  error.
- A review after an earlier NexKit review gets the previous round: the earlier findings,
  the fix rounds since (summary and note) and the diff since the reviewed commit. It
  reports a `resolution` for each earlier finding (new `previous_findings` field in the
  review result), accepts justified rejections, and treats changes asked for in a note as
  in scope.
- The review prompt names the base branch of its diff (it showed `$base`).

## 1.0.0

First release.

- Issue commands `/nexkit plan` and `/nexkit go`; pull request commands `/nexkit fix` and
  `/nexkit review`; a *Request changes* review starts a fix round.
- One reusable workflow with separated jobs: Claude runs without GitHub write access,
  publishing never runs repository code, and checks run without secrets.
- Independent read-only Claude review against the plan's acceptance criteria and the check
  results, posted as a pull request review and `nexkit/checks` / `nexkit/review` statuses.
- Bounded automatic fix rounds for failing checks and blocking findings; agent errors and
  blocked results stop and ask for a person.
- State kept in GitHub comments; no state branch or external storage.
- `nexkit init` and `nexkit doctor`; Claude Code plugin with `setup`, `request` and
  `status` skills.
- Runs on GitHub-hosted `ubuntu-24.04` with Claude Code 2.1.285 and Python 3.12, both
  installed by the pipeline; the CLI needs Python 3.12 or newer. A weekly workflow proposes
  new stable Claude Code versions, tested with a live smoke test before release.
- Works with a Claude subscription token or an Anthropic API key.
