SET LINESIZE 160 PAGESIZE 50
COL name FORMAT A12
COL open_mode FORMAT A12
COL tablespace_name FORMAT A12
COL username FORMAT A12
COL account_status FORMAT A14
COL job_name FORMAT A10
COL status FORMAT A10
COL errors FORMAT A40
SELECT name, open_mode FROM v$pdbs ORDER BY con_id;
ALTER SESSION SET CONTAINER = PDB1;
SELECT d.tablespace_name, ROUND(d.bytes/1048576,1) mb, ROUND(d.maxb/1048576,1) max_mb,
       ROUND((d.bytes-NVL(f.free,0))/d.base*100,1) pct_uso
FROM (SELECT tablespace_name, SUM(bytes) bytes, SUM(maxbytes) maxb,
             SUM(CASE WHEN autoextensible='YES' THEN maxbytes ELSE bytes END) base
      FROM dba_data_files WHERE tablespace_name LIKE 'TS_%' GROUP BY tablespace_name) d
LEFT JOIN (SELECT tablespace_name, SUM(bytes) free FROM dba_free_space GROUP BY tablespace_name) f
  ON f.tablespace_name = d.tablespace_name;
SELECT username, account_status, expiry_date, profile FROM dba_users WHERE username='LAB_EXPIRA';
SELECT owner, job_name, status, error#, SUBSTR(additional_info,1,60) errors FROM dba_scheduler_job_run_details WHERE job_name='JOB_FALLA' ORDER BY log_date;
