# Administración de la base de datos

## Resumen para la presentación

En este proyecto la base de datos es **PostgreSQL 16 autoalojado en un
contenedor Docker sobre una instancia EC2**. No es un servicio administrado
tipo Amazon RDS, Neon o Cloud SQL: el motor lo administra el equipo. Lo que sí
está implementado es la **administración de la base de datos**: roles separados,
privilegios mínimos, migraciones versionadas, respaldos, prueba de restauración,
aislamiento de red y manejo de secretos.

Conviene decirlo con precisión:

- **Servicio administrado**: el proveedor (AWS, Neon, Google) instala, actualiza,
  respalda y da soporte al motor. Tú solo usas el endpoint.
- **PostgreSQL autoalojado con administración**: el motor corre en tu
  infraestructura y tú te encargas de roles, permisos, respaldos, migraciones y
  operación.

En este proyecto se hizo lo segundo. Si el profesor pide específicamente un
servicio administrado, hay que migrar a RDS o Neon; al final de este documento
está la ruta.

## Qué se implementó

| Elemento | Implementación | Archivo |
| --- | --- | --- |
| Motor | PostgreSQL 16 Alpine en Docker | `docker-compose.prod.yml` |
| Persistencia | Volumen `pgdata` | `docker-compose.prod.yml` |
| Aislamiento | La BD no publica el puerto 5432; solo existe en la red interna `internal` | `docker-compose.prod.yml` |
| Rol de migraciones | `scei_admin`: dueño del esquema, ejecuta DDL con Alembic | `db/init/01-roles.sh` |
| Rol de la API | `scei_app`: solo `SELECT`, `INSERT`, `UPDATE`, `DELETE` | `db/init/01-roles.sh` |
| Privilegios futuros | `ALTER DEFAULT PRIVILEGES` para tablas y secuencias nuevas | `db/init/01-roles.sh` |
| Migraciones | Alembic versionado; contenedor `migrate` corre antes de la API | `alembic/`, `docker-compose.prod.yml` |
| Respaldos | `pg_dump -Fc`, retención de 7 días, directorio con permisos 700 | `scripts/backup.sh` |
| Restauración | Restaura el último respaldo en una BD temporal y cuenta usuarios | `scripts/restore_test.sh` |
| Auditoría | Logs de conexión/desconexión y consultas de más de 1 s | `docker-compose.prod.yml` |
| Secretos | Contraseñas en `.env.prod`, permisos 600, fuera de Git | `.env.prod`, `.gitignore` |

## Cómo comprobarlo

En el servidor, desde la carpeta de `scei_qr_api`:

```bash
bash scripts/verificar_bd.sh
```

El script muestra, sin imprimir contraseñas:

1. El contenedor `db` y su estado de salud.
2. La versión del motor.
3. Los roles `scei_admin` y `scei_app` con sus atributos.
4. El dueño de las tablas.
5. Que `scei_app` **no** puede crear tablas.
6. Los permisos de `scei_app` sobre `"Usuario"`.
7. La revisión de Alembic aplicada.
8. Que el puerto 5432 no está publicado.
9. Los respaldos recientes.

### Comandos individuales, si prefieres mostrarlos uno por uno

```bash
COMPOSE="docker compose --env-file .env.prod -f docker-compose.prod.yml"

# 1. Contenedor y salud
$COMPOSE ps db

# 2. Versión del motor
$COMPOSE exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version();"'

# 3. Roles
$COMPOSE exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\du"'

# 4. Dueño de las tablas
$COMPOSE exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT tablename, tableowner FROM pg_tables WHERE schemaname = '\''public'\'' ORDER BY tablename;"'

# 5. ¿La API puede crear tablas? Debe salir f (false)
$COMPOSE exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT has_schema_privilege('\''scei_app'\'', '\''public'\'', '\''CREATE'\'');"'

# 6. Permisos de scei_app sobre Usuario
$COMPOSE exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT privilege_type FROM information_schema.role_table_grants WHERE grantee = '\''scei_app'\'' AND table_name = '\''Usuario'\'' ORDER BY privilege_type;"'

# 7. Migración aplicada
$COMPOSE exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version_num FROM alembic_version;"'

# 8. Puerto publicado (no debe mostrar nada)
$COMPOSE port db 5432

# 9. Respaldos
ls -lh /home/ubuntu/backups
```

Resultados esperados:

- `scei_admin` es dueño de las tablas.
- `scei_app` tiene `SELECT`, `INSERT`, `UPDATE`, `DELETE`, pero **no** `CREATE`.
- `has_schema_privilege(... 'CREATE')` devuelve `f`.
- El puerto 5432 no está publicado.
- Hay archivos `scei_qr_<fecha>.dump`.

### Demostración de respaldo y restauración

```bash
bash scripts/backup.sh
ls -lh /home/ubuntu/backups
bash scripts/restore_test.sh
```

La última línea debe decir `Restauración de prueba OK` y mostrar el conteo de
usuarios de la BD restaurada.

## Guion corto para el profesor

> “La API nunca se conecta como superusuario. Hay dos roles: `scei_admin` es
> dueño del esquema y ejecuta las migraciones de Alembic; `scei_app` solo puede
> leer y escribir datos, no puede crear ni borrar tablas. Las migraciones corren
> en un contenedor aparte antes de levantar la API. Los respaldos se hacen con
> `pg_dump` en formato custom, se conservan 7 días y se prueba la restauración en
> una base temporal. PostgreSQL no publica el puerto 5432: solo es accesible
> desde la red interna del compose. Las contraseñas están en `.env.prod` con
> permisos 600 y fuera de Git.”

## Evidencia en el repositorio

- `db/init/01-roles.sh`: creación de roles y privilegios.
- `docker-compose.prod.yml`: red interna, volumen, healthcheck, logs.
- `alembic/`: migraciones versionadas.
- `scripts/backup.sh`: respaldo con retención.
- `scripts/restore_test.sh`: prueba de restauración.
- `scripts/verificar_bd.sh`: comprobación para la demo.
- `.env.prod.example`: variables y separación de URLs `DATABASE_URL` /
  `DIRECT_URL`.

## Si el profesor exige un servicio administrado

Hay dos caminos reales. En ambos, la aplicación no cambia: solo cambian
`DATABASE_URL` y `DIRECT_URL` en `.env.prod`.

### Opción A: Neon (PostgreSQL administrado, gratis para proyectos escolares)

1. Crear un proyecto en <https://neon.tech> con PostgreSQL 16.
2. Copiar la URL **pooled** en `DATABASE_URL` y la **directa** (sin `-pooler`) en
   `DIRECT_URL`.
3. Ejecutar las migraciones:
   ```bash
   docker compose --env-file .env.prod -f docker-compose.prod.yml run --rm migrate
   ```
4. Si hay datos que conservar, exportarlos con `pg_dump` y restaurarlos en Neon.
5. Reiniciar la API y probar.

Evidencia para el profesor:

- Panel de Neon con el proyecto y la versión de PostgreSQL.
- Endpoint y base de datos (sin mostrar la contraseña).
- Historial de ramas y ventana de restauración.
- `SELECT version();` ejecutado contra Neon.

### Opción B: Amazon RDS for PostgreSQL

1. Crear una instancia RDS PostgreSQL en la misma VPC que la EC2.
2. Configurar el Security Group para permitir 5432 solo desde la EC2.
3. Guardar el endpoint, usuario y contraseña en `.env.prod`.
4. Ejecutar migraciones y restaurar datos si hace falta.

Evidencia para el profesor:

- Consola de RDS: instancia `Available`, clase, versión y endpoint.
- Respaldos automáticos y retención configurada.
- Multi-AZ, si está habilitado.
- Métricas en CloudWatch.
- Security Group restringido a la EC2.

En cualquiera de las dos opciones, el argumento cambia: ya no sería “PostgreSQL
autoalojado con administración”, sino “servicio administrado por el proveedor,
con la aplicación conectada mediante endpoints y migraciones versionadas”.
