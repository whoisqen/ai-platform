-- Run by the table owner; the login roles of the collector and the archive job join the group roles.
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'audit_writer') THEN CREATE ROLE audit_writer NOLOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'audit_archiver') THEN CREATE ROLE audit_archiver NOLOGIN; END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS audit.actions (
  id text NOT NULL,
  call_id text NOT NULL,
  at timestamptz NOT NULL,
  starter text NOT NULL,
  session_id text NOT NULL,
  repository text NOT NULL,
  tool text NOT NULL,
  target text NOT NULL,
  outcome text NOT NULL,
  commit text NOT NULL,
  tokens bigint NOT NULL,
  PRIMARY KEY (at, id)
) PARTITION BY RANGE (at);

CREATE INDEX IF NOT EXISTS actions_starter ON audit.actions (starter, at);

-- Days are UTC.
CREATE OR REPLACE FUNCTION audit.ensure_partitions(first date, last date) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE d date;
BEGIN
  FOR d IN SELECT generate_series(first, last, interval '1 day')::date LOOP
    EXECUTE format('CREATE TABLE IF NOT EXISTS audit.%I PARTITION OF audit.actions FOR VALUES FROM (%L) TO (%L)',
      'actions_' || to_char(d, 'YYYYMMDD'), d || ' 00:00+00', (d + 1) || ' 00:00+00');
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION audit.partition_days() RETURNS SETOF date
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT to_date(right(c.relname, 8), 'YYYYMMDD') FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
  WHERE i.inhparent = 'audit.actions'::regclass ORDER BY 1
$$;

CREATE OR REPLACE FUNCTION audit.drop_partition(day date, archived bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE name text := 'actions_' || to_char(day, 'YYYYMMDD'); found bigint;
BEGIN
  IF day >= (now() AT TIME ZONE 'UTC')::date - 30 THEN
    RAISE EXCEPTION 'day % is younger than 30 days', day;
  END IF;
  EXECUTE format('LOCK TABLE audit.%I IN ACCESS EXCLUSIVE MODE', name);
  EXECUTE format('SELECT count(*) FROM audit.%I', name) INTO found;
  IF found <> archived THEN
    RAISE EXCEPTION 'day % holds % records, % were archived', day, found, archived;
  END IF;
  EXECUTE format('DROP TABLE audit.%I', name);
END $$;

REVOKE ALL ON FUNCTION audit.ensure_partitions(date, date), audit.partition_days(), audit.drop_partition(date, bigint) FROM PUBLIC;
GRANT USAGE ON SCHEMA audit TO audit_writer, audit_archiver;
GRANT INSERT ON audit.actions TO audit_writer;
GRANT SELECT ON audit.actions TO audit_archiver;
GRANT EXECUTE ON FUNCTION audit.ensure_partitions(date, date), audit.partition_days(), audit.drop_partition(date, bigint) TO audit_archiver;
