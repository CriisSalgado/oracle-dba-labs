WHENEVER SQLERROR EXIT FAILURE
ALTER SESSION SET CONTAINER = PDB1;
-- Ejecutar como SYS dentro de PDB1 (ALTER SESSION SET CONTAINER = PDB1). Idempotente.
-- Escenarios de monitoreo: tablespace ~90 %, autoextend cerca del MAXSIZE, cuenta por vencer, job fallido.
DECLARE
  n NUMBER;
  PROCEDURE ex(s VARCHAR2) IS BEGIN EXECUTE IMMEDIATE s; END;
BEGIN
  -- 1) tablespace pequeno al ~90 %
  SELECT COUNT(*) INTO n FROM dba_tablespaces WHERE tablespace_name='TS_LLENO';
  IF n = 0 THEN
    ex('CREATE TABLESPACE ts_lleno DATAFILE SIZE 10M AUTOEXTEND OFF');
  END IF;
  -- 2) tablespace con autoextend cerca de su MAXSIZE
  SELECT COUNT(*) INTO n FROM dba_tablespaces WHERE tablespace_name='TS_AUTOEXT';
  IF n = 0 THEN
    ex('CREATE TABLESPACE ts_autoext DATAFILE SIZE 10M AUTOEXTEND ON NEXT 1M MAXSIZE 20M');
  END IF;
  -- 3) perfil y usuario por vencer
  SELECT COUNT(*) INTO n FROM dba_profiles WHERE profile='LAB_PERFIL_CORTO';
  IF n = 0 THEN
    ex('CREATE PROFILE lab_perfil_corto LIMIT PASSWORD_LIFE_TIME 2 PASSWORD_GRACE_TIME 7 FAILED_LOGIN_ATTEMPTS 10');
  END IF;
  SELECT COUNT(*) INTO n FROM dba_users WHERE username='LAB_EXPIRA';
  IF n = 0 THEN
    ex('CREATE USER lab_expira IDENTIFIED BY "' || SYS_CONTEXT('USERENV','DB_NAME') || '_Lab#' || DBMS_RANDOM.STRING('x',10) || '" PROFILE lab_perfil_corto');
    ex('GRANT CREATE SESSION TO lab_expira');
  END IF;
  -- 4) usuario duenio de objetos de relleno
  SELECT COUNT(*) INTO n FROM dba_users WHERE username='LAB_DATA';
  IF n = 0 THEN
    ex('CREATE USER lab_data NO AUTHENTICATION QUOTA UNLIMITED ON ts_lleno QUOTA UNLIMITED ON ts_autoext');
  END IF;
END;
/
-- Relleno hasta ~90 % de uso (usado = tamano del datafile - espacio libre; base = MAXSIZE si hay autoextend)
DECLARE
  PROCEDURE llena(t VARCHAR2, tab VARCHAR2) IS
    n NUMBER; usado NUMBER; base NUMBER;
  BEGIN
    SELECT COUNT(*) INTO n FROM dba_tables WHERE owner='LAB_DATA' AND table_name=tab;
    IF n > 0 THEN RETURN; END IF;
    EXECUTE IMMEDIATE 'CREATE TABLE lab_data.'||tab||' (c CHAR(2000)) TABLESPACE '||t||' PCTFREE 0';
    FOR i IN 1..5000 LOOP
      SELECT SUM(CASE WHEN autoextensible='YES' THEN maxbytes ELSE bytes END), SUM(bytes)
        INTO base, usado FROM dba_data_files WHERE tablespace_name=t;
      SELECT usado - NVL(SUM(bytes),0) INTO usado FROM dba_free_space WHERE tablespace_name=t;
      EXIT WHEN usado/base >= 0.90;
      BEGIN
        EXECUTE IMMEDIATE 'INSERT INTO lab_data.'||tab||' SELECT ''x'' FROM dual CONNECT BY LEVEL <= 20';
        COMMIT;
      EXCEPTION WHEN OTHERS THEN EXIT; -- ORA-01653: lleno
      END;
    END LOOP;
  END;
BEGIN
  llena('TS_LLENO','RELLENO1');
  llena('TS_AUTOEXT','RELLENO2');
END;
/
-- 5) job del scheduler que falla a proposito
DECLARE n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dba_scheduler_jobs WHERE owner='LAB_DATA' AND job_name='JOB_FALLA';
  IF n = 0 THEN
    DBMS_SCHEDULER.CREATE_JOB(
      job_name => 'LAB_DATA.JOB_FALLA', job_type => 'PLSQL_BLOCK',
      job_action => 'BEGIN RAISE_APPLICATION_ERROR(-20001, ''falla de prueba del lab''); END;',
      enabled => FALSE, auto_drop => FALSE);
  END IF;
END;
/
DECLARE n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dba_scheduler_job_run_details WHERE owner='LAB_DATA' AND job_name='JOB_FALLA';
  IF n = 0 THEN
    DBMS_SCHEDULER.RUN_JOB('LAB_DATA.JOB_FALLA', use_current_session => TRUE);
  END IF;
EXCEPTION WHEN OTHERS THEN NULL; -- el error es el objetivo
END;
/
