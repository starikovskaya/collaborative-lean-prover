import Missions.Demo.Core.Defs

open Demo

theorem solution (n : Nat) : sumSq (n + 1) = sumSq n + (n + 1) ^ 2 := by
  rfl

