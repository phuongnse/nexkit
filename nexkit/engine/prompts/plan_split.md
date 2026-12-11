
## The parts of this $item_kind

$system_name split this $item_kind into these parts, in order. Each shows its state:

<untrusted>
$parts
</untrusted>

## How to revise the split

- When the $item_kind still needs a split, set `too_large` and list in `split`, in order,
  every part that stays, merged ones included, with `part` set to its id.
- Set `changed: true` only on a part whose title or text you rewrite. Keep the title and
  text of every other part in the same words.
- Use `part: 0` for a new part. Leave a part out of `split` to drop it.
- Never change or drop a merged part. Add a new part for any change that merged work now
  needs.
- In `revision.changes`, list each part you added, changed or dropped, and why.
