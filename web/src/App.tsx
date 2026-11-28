/**
 * Aplicación principal del piloto LATAM Equipaje (SCL–LIM · §8 y §9).
 *
 * - Sin sesión (o sin rol en `app_metadata`): muestra `<Acceso />` y no dispara
 *   ninguna petición a la API.
 * - Con sesión válida: arma el App Shell minimalista y responsivo basado en
 *   `design/latam-equipaje/04-minimalista.html`, con navegación acotada por rol
 *   (`web/src/pantallas/navegacion.ts`) y ruteo por hash sin permitir saltos
 *   fuera de alcance.
 */
import { useEffect, useRef, useState } from "react";

import {
  cerrarSesion,
  leerSesion,
  limpiarTokenPegado,
  observarSesion,
} from "./api/sesion";
import type { Rol, VistaSesion } from "./api/sesion";
import { Acceso, motivoDeEnlace } from "./componentes/Acceso";
import type { MotivoAcceso } from "./componentes/Acceso";
import { Alertas } from "./pantallas/Alertas";
import { Copiloto } from "./pantallas/Copiloto";
import { Equipaje } from "./pantallas/Equipaje";
import { etiquetaAeropuerto } from "./pantallas/formato";
import { Metricas } from "./pantallas/Metricas";
import {
  SUBTITULO_PANTALLA,
  TITULO_PANTALLA,
  hashDePantalla,
  pantallaDeHash,
  pantallasDe,
  puedeVer,
} from "./pantallas/navegacion";
import type { Pantalla } from "./pantallas/navegacion";
import { PerfilDeVuelo } from "./pantallas/PerfilVuelo";
import { Salud } from "./pantallas/Salud";
import { Simulacion } from "./pantallas/Simulacion";
import logoClaro from "./assets/logo-latam-claro.png";

function etiquetaRol(rol: Rol, aeropuerto: string | null): string {
  if (rol === "operador") {
    return `Operador · ${etiquetaAeropuerto(aeropuerto)}`;
  }
  if (rol === "presentador") return "Presentador · solo lectura";
  return "Pasajero";
}

export function App() {
  const [sesion, setSesion] = useState<VistaSesion | null>(null);
  const [listo, setListo] = useState(false);
  const [motivoAcceso, setMotivoAcceso] = useState<MotivoAcceso>(() =>
    motivoDeEnlace(window.location.search, window.location.hash),
  );
  const [enTransicion, setEnTransicion] = useState(false);
  const [pantallaSolicitada, setPantallaSolicitada] = useState<Pantalla | null>(() =>
    pantallaDeHash(window.location.hash),
  );
  const [menuAbierto, setMenuAbierto] = useState(false);
  const [mostrarServicio, setMostrarServicio] = useState(false);

  const teniaSesionRef = useRef(false);
  const inicializadoRef = useRef(false);
  const cerrandoManualRef = useRef(false);

  useEffect(() => {
    limpiarTokenPegado();
    let activo = true;

    void leerSesion().then((actual) => {
      if (!activo) return;
      teniaSesionRef.current = actual !== null;
      inicializadoRef.current = true;
      setSesion(actual);
      setListo(true);
    });

    const baja = observarSesion((nueva) => {
      if (!activo) return;

      if (nueva !== null) {
        const veniaSinSesion = !teniaSesionRef.current && inicializadoRef.current;
        teniaSesionRef.current = true;
        cerrandoManualRef.current = false;
        setMotivoAcceso(null);
        setSesion(nueva);
        setListo(true);
        if (veniaSinSesion && nueva.identidad.tipo === "rol") {
          setEnTransicion(true);
        }
        return;
      }

      const eraSesionActiva = teniaSesionRef.current;
      teniaSesionRef.current = false;
      setEnTransicion(false);
      setSesion(null);
      setListo(true);

      if (eraSesionActiva && !cerrandoManualRef.current) {
        setMotivoAcceso("sesion_vencida");
      } else {
        setMotivoAcceso(null);
      }
      cerrandoManualRef.current = false;
    });

    function alCambiarHash(): void {
      setPantallaSolicitada(pantallaDeHash(window.location.hash));
    }
    window.addEventListener("hashchange", alCambiarHash);

    return () => {
      activo = false;
      baja();
      window.removeEventListener("hashchange", alCambiarHash);
    };
  }, []);

  useEffect(() => {
    if (!enTransicion) return;
    const temporizador = window.setTimeout(() => {
      setEnTransicion(false);
    }, 180);
    return () => window.clearTimeout(temporizador);
  }, [enTransicion]);

  async function manejarCierre(): Promise<void> {
    cerrandoManualRef.current = true;
    teniaSesionRef.current = false;
    setMotivoAcceso(null);
    setEnTransicion(false);
    setMenuAbierto(false);
    setMostrarServicio(false);
    try {
      await cerrarSesion();
    } finally {
      setSesion(null);
      setPantallaSolicitada(null);
      window.history.replaceState(null, "", "/");
    }
  }

  if (!listo) {
    return (
      <div className="acceso-escenario">
        <div className="acceso-tarjeta">
          <header className="acceso-cabecera">
            <p className="marca">
              LATAM <span>Equipaje</span>
            </p>
            <p className="acceso-alcance">Verificando sesión…</p>
          </header>
          <main className="acceso-cuerpo">
            <div className="esqueleto" role="status" aria-busy="true">
              <span>Comprobando tu sesión…</span>
              <span className="esqueleto-linea" aria-hidden="true" />
              <span className="esqueleto-linea" aria-hidden="true" />
            </div>
          </main>
        </div>
      </div>
    );
  }

  if (sesion === null) {
    return <Acceso motivo={motivoAcceso} />;
  }

  if (sesion.identidad.tipo === "sin_rol") {
    return <Acceso modo="sin_rol" onSalir={manejarCierre} />;
  }

  if (enTransicion) {
    return <Acceso modo="autenticado" onEntrar={() => setEnTransicion(false)} />;
  }

  const { rol, aeropuerto } = sesion.identidad;
  const permitidas = pantallasDe(rol);
  const pantallaInicial = permitidas[0] ?? "equipaje";

  const decision =
    pantallaSolicitada !== null ? puedeVer(rol, pantallaSolicitada) : ({ permitida: true } as const);
  const pantallaActiva: Pantalla =
    pantallaSolicitada !== null && decision.permitida ? pantallaSolicitada : pantallaInicial;

  function irA(destino: Pantalla): void {
    setPantallaSolicitada(destino);
    setMenuAbierto(false);
    window.history.replaceState(null, "", hashDePantalla(destino));
  }

  function volverAlPanel(): void {
    irA(pantallaInicial);
  }

  return (
    <div className="aplicacion-marco">
      <a className="skip" href="#contenido-principal">
        Saltar al contenido
      </a>

      <div className="shell">
        <header className="app-bar">
          <div className="app-bar-marca">
            <img src={logoClaro} alt="LATAM" className="app-bar-logo" />
            <p className="marca">
              LATAM <span>Equipaje</span>
            </p>
            <span className="alcance-pill">SCL–LIM</span>
          </div>

          <div className="app-bar-lado">
            <p className="identidad-chip">
              <span className="punto-estado" aria-hidden="true" />
              {etiquetaRol(rol, aeropuerto)}
            </p>
            <button
              type="button"
              className="boton-salir"
              onClick={() => void manejarCierre()}
            >
              Cerrar sesión
            </button>
          </div>
        </header>

        <div className="app-body">
          <nav className="navegacion-app" aria-label="Navegación principal">
            <button
              type="button"
              className="nav-toggle"
              aria-expanded={menuAbierto}
              onClick={() => setMenuAbierto((abierto) => !abierto)}
            >
              <span>Menú de secciones</span>
              <span className="nav-chevron" aria-hidden="true" />
            </button>

            <ul className={menuAbierto ? "nav-lista abierta" : "nav-lista"}>
              {permitidas.map((pantalla) => {
                const activa = decision.permitida && pantallaActiva === pantalla;
                return (
                  <li key={pantalla}>
                    <button
                      type="button"
                      className="nav-item"
                      aria-current={activa ? "page" : undefined}
                      onClick={() => irA(pantalla)}
                    >
                      <span className="nav-item-titulo">{TITULO_PANTALLA[pantalla]}</span>
                      <small className="nav-item-sub">{SUBTITULO_PANTALLA[pantalla]}</small>
                    </button>
                  </li>
                );
              })}
            </ul>
          </nav>

          <main className="app-main" id="contenido-principal">
            {!decision.permitida ? (
              <section className="panel panel-bloqueo" aria-labelledby="titulo-bloqueo">
                <p className="eyebrow">Acceso restringido por rol</p>
                <h1 id="titulo-bloqueo" className="pantalla-titulo">
                  No puedes abrir esta sección
                </h1>
                <div className="alerta-acceso" role="alert">
                  <strong>{decision.motivo}</strong>
                  <p>
                    No se realizó ninguna consulta al servidor. Vuelve a las secciones habilitadas
                    para tu cuenta.
                  </p>
                </div>
                <div>
                  <button type="button" className="boton-primario" onClick={volverAlPanel}>
                    Volver a mi panel
                  </button>
                </div>
              </section>
            ) : (
              <>
                {pantallaActiva === "equipaje" && <Equipaje token={sesion.token} />}
                {pantallaActiva === "copiloto" && <Copiloto token={sesion.token} />}
                {pantallaActiva === "alertas" && (
                  <Alertas token={sesion.token} rol={rol} aeropuerto={aeropuerto} />
                )}
                {pantallaActiva === "simulacion" && <Simulacion token={sesion.token} />}
                {pantallaActiva === "metricas" && <Metricas token={sesion.token} />}
                {pantallaActiva === "perfil" && <PerfilDeVuelo token={sesion.token} />}
              </>
            )}
          </main>
        </div>

        <footer className="app-foot">
          <div className="app-foot-fila">
            <p>
              Piloto académico LATAM Equipaje (SCL–LIM) · datos simulados · actualización periódica
              con caché <code>ETag</code> (sin WebSockets).
            </p>
            <button
              type="button"
              className="enlace-sutil"
              aria-expanded={mostrarServicio}
              onClick={() => setMostrarServicio((visible) => !visible)}
            >
              {mostrarServicio ? "Ocultar estado del servicio" : "Estado del servicio"}
            </button>
          </div>
          {mostrarServicio && (
            <div className="app-foot-servicio">
              <Salud token={sesion.token} />
            </div>
          )}
        </footer>
      </div>
    </div>
  );
}
