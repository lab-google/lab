-- Natural numbers denote cents. Accrual is not a cash settlement.
def accrued (threshold rate cap total : Nat) : Nat :=
  if total < threshold then 0 else min cap (total * rate / 100)

def delta (threshold rate cap prior amount : Nat) (topup : Bool) : Nat :=
  if topup then 0 else
    accrued threshold rate cap (prior + amount) - accrued threshold rate cap prior

theorem accrued_bounded (t r c n : Nat) : accrued t r c n ≤ c := by
  unfold accrued
  split
  · exact Nat.zero_le _
  · exact Nat.min_le_left _ _

theorem delta_bounded (t r c n x : Nat) (b : Bool) : delta t r c n x b ≤ c := by
  cases b
  · exact Nat.le_trans (Nat.sub_le _ _) (accrued_bounded t r c (n + x))
  · exact Nat.zero_le _

theorem topup_excluded (t r c n x : Nat) : delta t r c n x true = 0 := by
  rfl

-- Whole TWD, half-up on the aggregate; the prior payment excludes this period.
def periodAward (num den cap spend : Nat) : Nat :=
  min cap ((2 * spend * num + den) / (2 * den))

def extra (num den cap total prior spend paid : Nat) (ok : Bool) : Nat :=
  let old := periodAward num den cap prior
  if ok then min (periodAward num den cap (prior + spend) - old) (total - paid - old)
  else 0

theorem extra_within_remaining (num den cap total prior spend paid : Nat) (ok : Bool) :
    extra num den cap total prior spend paid ok ≤ total - paid - periodAward num den cap prior := by
  cases ok
  · exact Nat.zero_le _
  · exact Nat.min_le_right _ _

theorem extra_excluded (num den cap total prior spend paid : Nat) :
    extra num den cap total prior spend paid false = 0 := by
  rfl
