-- A flow's newest run (packages-flows-workers-pages, design decision 6): the Flows page reads one
-- per flow. Expand-only: one index, which the previous release ignores. run_flow_id, a prefix of
-- it, stays for now (convention 15).
CREATE INDEX run_flow_created_at ON fcon.run (tenant_id, flow_id, created_at, id);
