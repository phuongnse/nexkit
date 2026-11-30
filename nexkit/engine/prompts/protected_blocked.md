- When the change must modify a protected $protected_kind, do not change it. Return
  `status: blocked`, give the reason in `blocker` and list the $protected_kinds in `protected`: a
  person makes that change by hand.
