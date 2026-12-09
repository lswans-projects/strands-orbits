# Visual attitude frames

### Added
- `strands_orbits.viz.attitude`: nadir-pointing quaternion frames for the visual. Demo attitude model, not a flight model.
- Optional Basilisk run (hub, point-mass Earth gravity, `hillPoint`, `attTrackingError`, `mrpFeedback`) when `ORBITS_ENABLE_BASILISK=true` and `bsk` is installed.
- Kinematic nadir fallback labelled `kinematic (not Basilisk)`.
