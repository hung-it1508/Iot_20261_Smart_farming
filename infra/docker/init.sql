\getenv app_password APP_DB_PASSWORD
CREATE ROLE garden LOGIN PASSWORD :'app_password';
GRANT CONNECT ON DATABASE garden TO garden;
GRANT USAGE, CREATE ON SCHEMA public TO garden;
