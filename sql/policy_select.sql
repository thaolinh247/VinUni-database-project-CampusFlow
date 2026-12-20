-- =====================================================================
-- CampusFlow — reference query: which access policy applies to an entry
-- Used inside sp_entry. Inputs: @ptype (person_type_id), @vtype (vehicle_type_id),
-- @gate (gate_id of the entry lane), @t (TIME of the entry, from NOW(3)).
-- Winner: highest priority, then DENY over ALLOW (decision §9.8), then the most specific
-- policy, then the lowest policy_id. No row -> ALLOW, no dwell limit (policy_id NULL).
-- =====================================================================
SELECT policy_id, action, max_dwell_minutes
FROM access_policies
WHERE status = 'ACTIVE'
  AND (person_type_id  IS NULL OR person_type_id  = @ptype)
  AND (vehicle_type_id IS NULL OR vehicle_type_id = @vtype)
  AND (gate_id         IS NULL OR gate_id         = @gate)
  AND (time_from IS NULL                                            -- all day
       OR (time_from < time_to AND @t >= time_from AND @t < time_to) -- same-day window
       OR (time_from > time_to AND (@t >= time_from OR @t < time_to))) -- crosses midnight
ORDER BY priority DESC,
         (action = 'DENY') DESC,
         ((person_type_id IS NOT NULL) + (vehicle_type_id IS NOT NULL) + (gate_id IS NOT NULL)) DESC,
         policy_id ASC
LIMIT 1;
