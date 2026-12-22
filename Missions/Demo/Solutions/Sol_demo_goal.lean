import Missions.Demo.Core.Defs
import Missions.Demo.Core.Thm_sumSq_succ

open Demo

-- Proof sketch: uses the milestone `sumSq_succ` (still open or proved elsewhere).
theorem solution : sumSq 3 = 14 := by
  have h2 := sumSq_succ 2
  have h1 := sumSq_succ 1
  have h0 := sumSq_succ 0
  have z : sumSq 0 = 0 := rfl
  simp at h2 h1 h0
  omega

