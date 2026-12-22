namespace Demo

/-- `sumSq n = 1^2 + 2^2 + ... + n^2`. -/
def sumSq : Nat → Nat
  | 0 => 0
  | n + 1 => sumSq n + (n + 1) ^ 2

end Demo
