## Acceptance criteria of the plan

The criteria that the approved plan below lists, which the review checks this $change_kind
against:

<untrusted>
$criteria
</untrusted>

The note above may change what the work must do. Decide from its words which of these
criteria it adds, changes or drops.

- A note that changes a requirement changes its criterion: "allow names up to 200
  characters" changes the criterion "a name has at most 100 characters". A note that changes
  no requirement changes none: "fix the typo in the error message" is one.
- When the note changes any criterion, return the whole revised list in
  `acceptance_criteria`. Keep each criterion the note does not touch word for word, and
  write each new or changed one as one behaviour that the review can observe and verify.
  $system_name rewrites the plan's criteria with your list, and the review then checks the
  $change_kind against it.
- When the note changes none, return an empty list or leave `acceptance_criteria` out.
- Change a criterion only for what the note asks. Feedback from failing checks or from the
  review is not a change of requirements.
- When the note asks for no change at all, such as a question, thanks or a remark, answer it in
  `summary`, change no files, leave `acceptance_criteria` empty and return `no_change_asked: true`.
  Otherwise leave `no_change_asked` out or false.
- When the branch already does what the note asks, such as an earlier round having made the
  change, change no files. Say in `summary` what in the branch does it, return the revised
  criteria as above and return `already_done: true`. Otherwise leave `already_done` out or false.

