# E-stop link-state restoration

- Preserve link and safe-mode state across an e-stop.
- Do not let a no-op e-stop clearance restore a lost link.
- Restore the pre-e-stop state only after a real e-stop clears.
- Add the regressions to the E11 attack-eval mapping.
