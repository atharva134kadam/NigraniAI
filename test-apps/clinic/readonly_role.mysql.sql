
-- MySQL read-only user

CREATE USER IF NOT EXISTS 'nigrani_reader'@'%'
IDENTIFIED BY 'reader_secret';

GRANT SELECT ON clinic.* TO 'nigrani_reader'@'%';
