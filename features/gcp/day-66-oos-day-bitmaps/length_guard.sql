-- Day 66 guard: BIT_OR on BYTES "requires input BYTES to have the same length". A store that sends a 3-byte bitmap
-- next to a 4-byte one must make the query fail rather than return a silently padded or truncated answer.
SELECT TO_HEX(BIT_OR(oos)) AS any_store
FROM UNNEST([FROM_HEX('{a}'), FROM_HEX('{b}')]) AS oos
