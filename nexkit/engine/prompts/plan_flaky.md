

  For a failure that happens only at times, such as a flaky test, make the criterion a
  test that reproduces the cause on every run, for example by forcing the delay or the
  race, when one is possible. Repeated passes do not show the cause is gone. When a
  behaviour cannot be shown by a test or a check, say so in `risks`, so the person knows
  to confirm it.
