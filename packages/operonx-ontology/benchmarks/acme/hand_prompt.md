Notes on the ACME insurance database (SQLite), written by the analyst who knows it:

- A policy is a row of `policy` (policy_identifier, policy_number). People say "policy number"
  for policy_number.
- Parties (people and organizations) are in `party`; names are in `person` (first_name,
  last_name) and `organization`. The policy holder and the agent of a policy are rows of
  `agreement_party_role` (agreement_identifier = policy_identifier, party_identifier,
  party_role_code 'PH' for the policy holder, 'AG' for the agent). "Agent id" and "policy
  holder id" mean party_identifier.
- A policy has coverage periods in `policy_coverage_detail` (policy_identifier, effective and
  expiration dates). A premium is a `policy_amount` row (policy_amount, policy_identifier,
  policy_coverage_detail_identifier) whose policy_amount_identifier is listed in `premium`.
- A claim is a row of `claim` (claim_identifier, company_claim_number = "claim number",
  claim_open_date, claim_close_date, catastrophe_identifier → `catastrophe`.catastrophe_name).
  A claim is made under a coverage: `claim_coverage` (claim_identifier,
  policy_coverage_detail_identifier) → policy_coverage_detail → policy.
- A claim's amounts are `claim_amount` rows (claim_identifier, claim_amount); which kind each
  is depends on the table that lists its claim_amount_identifier: `loss_payment`,
  `loss_reserve`, `expense_payment`, `expense_reserve`.
- Total loss = loss payment + loss reserve + expense payment + expense reserve. Loss ratio =
  total loss / the premium of the coverage claimed. Time to settle = claim_close_date -
  claim_open_date in days (julianday). Average policy size = total premium / number of
  policies.
