# Titles of CI issues

This page is for a person who reads the title of a `bug` or `nexkit:flaky` issue that NexKit opened for a CI failure. After reading it, you know how NexKit words each title and which failure each title form names.

## Titles of CI issues

An issue for a CI failure says what fails, where, and whether it fails at times or on the branch, in plain words. The body keeps the full names, files and lines. These rules write the title:

- Double quotes mark a test, job or step name. There are no backticks, and a name is never shortened.
- A test is named by the last segment of its annotation's title, after the last ` › ` or ` > `, and by its file name.
- A title is cut only past GitHub's 256 characters, at a word boundary. A cut title ends with "(cut: the issue's first line holds it whole)", and the issue's body then opens with "The whole title:" and the title in a code span, or in a fenced block when it is too long for one, before the mentions.
- A red branch's title names the failures of its latest attempt: one, or up to three of one kind when they are tests, jobs or steps, else how many.
- An annotation names a failure by its title, or else by its file and line. The runner's own "Process completed with exit code" names nothing. A job without an annotation that names a failure is named by its first failed step and its job, or by the job alone when that step has the job's name or when no step failed. The message of the job's first error annotation never goes in the title. Together with the step, it tells failures apart: a step that fails the same way in several jobs or workflows is one failure with one issue.

| Failure | Title |
|---|---|
| A test | Test "a customer pays for an order and the shop shows the receipt" in order-checkout.spec.ts fails at times on main |
| A Vitest test | Test "pages through more than twenty orders" in OrderHistory.test.tsx fails at times on main |
| An annotation with only a file and line | Line 12 of src/orders.ts fails at times on main |
| An annotation with only a file | src/orders.ts fails at times on main |
| A job, or a step named like its job | Job "Integration tests" in ci.yml fails at times on main |
| A step | Step "Unit tests" of job "Lint and unit tests" in ci.yml fails at times on main |
| A step that failed the same way in several jobs | Step "Run actions/setup-dotnet@v5" in 3 jobs of ci.yml fails at times on main |
| Runs with no failed job, two within a day | ci.yml does not start at times on main |
| A run with more than five new failures | Run 123 of ci.yml failed in 7 ways at once on main |
| A run with more than five new tests that failed and then passed when run again | Run 123 of ci.yml ran 7 flaky tests again at once on main |
| A red branch | Steps "Lint" and "Unit tests" in ci.yml fail on main |
| A red branch, failures of several kinds or more than three | ci.yml fails in 4 ways on main |
| A red branch, two annotations with only a file and line | ci.yml fails in 2 ways on main |
| A red branch with no failed job, also when run again | ci.yml does not start on main |

The marker, not the title, ties a failure to its issue, so an older title keeps its records.
