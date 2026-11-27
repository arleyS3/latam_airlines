-- 016_nombre_zona.sql · el canal de pasajeros nombra la zona de su última
-- lectura sin abrirle el catálogo de nodos (S6.2 · T35 de
-- odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §2 (ausencia de escaneo ≠ pérdida; vocabulario controlado;
-- un equipaje por consulta de pasajero), §5.2 (respuesta mixta del Copiloto: el
-- segmento `ESTADO` se entiende a la primera, nombra la zona por su
-- `nombre_zona` y no publica códigos internos) y §8 (RLS activa, mínimo
-- privilegio, el pasajero solo ve lo suyo al corte).
--
-- Problema que resuelve. La frase del segmento `ESTADO` debe nombrar la zona
-- por su nombre y nunca por el `nodo_id`, pero la política
-- `nodo_lectura_por_rol` de 002_rls.sql solo devuelve filas de `public.nodo` al
-- `presentador` y al `operador` de ese aeropuerto: la transacción de un
-- `pasajero` —justamente el canal de §5.2— obtiene **cero** filas. Sin cambiar
-- eso, el nombre de la zona no puede llegar a la frase del pasajero.
--
-- Solución, con el mismo patrón que `seguridad.nodo_local` y
-- `seguridad.conexion_visible` de 002_rls.sql: una función `security definer`
-- que resuelve **un solo** nombre y solo cuando el nodo pertenece a una lectura
-- CONFIRMADO, al corte, de un equipaje visible para el llamante. La función:
--
--   · no amplía la política de `public.nodo`: la tabla sigue sin ser legible
--     por el pasajero (ni por columnas ni por filas);
--   · no expone el catálogo: una fila por nombre consultado, nunca un listado,
--     y únicamente de nodos que el llamante ya ve en el estado de su equipaje;
--   · hereda de `seguridad.equipaje_visible(text)` el alcance de fila de §8
--     (pasajero el propio; operador el de su aeropuerto; presentador todos) y
--     de `seguridad.corte_utc()` el corte efectivo de la transacción, así que
--     no adelanta una zona que al corte todavía no existía;
--   · devuelve NULL —nunca un error— cuando no hay nada que nombrar, para que
--     el llamador pueda degradar la frase sin inventar datos.
--
-- El repositorio del Copiloto (`api/app/db/copiloto.py`) la llama en la **misma**
-- sentencia que ya lee los eventos del equipaje: no agrega viajes a la base.
--
-- Se aplica una sola vez por base, después de 002_rls.sql y de 015, en una única
-- transacción: si algo falla, no queda una función a medio publicar.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/016_nombre_zona.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Un nombre, acotado a las lecturas del equipaje visible al corte
-- ---------------------------------------------------------------------------
create function seguridad.nombre_zona(p_equipaje_id text, p_nodo_id text)
returns text
language sql
stable
security definer
set search_path = pg_catalog
as $$
    -- SECURITY DEFINER por el mismo motivo que `equipaje_visible`: el nombre
    -- vive en `public.nodo`, que el pasajero no puede leer, y evaluarlo desde
    -- su propia transacción devolvería NULL siempre. La función solo responde
    -- el nombre de un nodo del que el llamante ya ve una lectura confirmada.
    select n.nombre_zona
      from public.nodo n
     where n.nodo_id = p_nodo_id
       and seguridad.equipaje_visible(p_equipaje_id)
       and exists (
           select 1
             from public.evento_escaneo ev
            where ev.equipaje_id = p_equipaje_id
              and ev.nodo_id = p_nodo_id
              and ev.resultado_lectura = 'CONFIRMADO'
              and ev.fecha_hora_utc <= seguridad.corte_utc()
       )
$$;

comment on function seguridad.nombre_zona(text, text) is
    'Nombre de la zona de una lectura confirmada al corte del equipaje visible para la sesión (§2, §5.2, §8). Una fila, nunca el catálogo: NULL si el nodo no es de una lectura visible.';

-- ---------------------------------------------------------------------------
-- 2. ACL explícita y mínimo privilegio sobre la función nueva
-- ---------------------------------------------------------------------------
-- Igual que 002, 003, 008, 010, 014 y 015: se revoca sobre este objeto
-- concreto, sin tocar los `ALTER DEFAULT PRIVILEGES` (afectarían objetos
-- ajenos). Solo el API la ejecuta; `anon` y `authenticated` no existen en este
-- servicio, pero si el proyecto los crea quedan cerrados.
revoke all on function seguridad.nombre_zona(text, text) from public;
grant execute on function seguridad.nombre_zona(text, text) to api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on function seguridad.nombre_zona(text, text) from %I', v_rol);
    end loop;
end
$$;

commit;
