/**
 * Pantalla de acceso con correo y contraseña (`AGENT.md` §8).
 *
 * Diseño split-screen moderno y responsivo con ambos logos de marca:
 * - Panel lateral índigo profundo con el logo para fondo oscuro.
 * - Panel de formulario sobre superficie blanca con el logo para fondo claro.
 *
 * Cubre todos los estados de acceso sin improvisar vacíos ni filtrar secretos:
 * sin configuración, reposo, validación de correo/contraseña, ingresando,
 * sesión vencida, error de credenciales/red/proveedor, sesión ya abierta y
 * sesión válida sin rol asignado.
 */
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { configuracion, entrarConClave } from "../api/sesion";
import type { CodigoErrorClave } from "../api/sesion";
import logoClaro from "../assets/logo-latam-claro.png";
import logoOscuro from "../assets/logo-latam-oscuro.png";

export type ModoAcceso = "formulario" | "autenticado" | "sin_rol";
export type MotivoAcceso = "enlace_vencido" | "sesion_vencida" | null;

export type PropsAcceso = {
  modo?: ModoAcceso;
  motivo?: MotivoAcceso;
  onEntrar?: () => void;
  onSalir?: () => void | Promise<void>;
};

type FaseFormulario = "reposo" | "enviando" | "error";

type CuentaDemo = {
  rol: string;
  detalle: string;
  correo: string;
};

const CUENTAS_DEMO: readonly CuentaDemo[] = [
  {
    rol: "Pasajero",
    detalle: "Estado y Copiloto",
    correo: "jensluna89+pasajero@gmail.com",
  },
  {
    rol: "Operador · LIM",
    detalle: "Alertas A*, decisiones y ML",
    correo: "jensluna89+operador@gmail.com",
  },
  {
    rol: "Presentador",
    detalle: "Solo lectura",
    correo: "jensluna89+presentador@gmail.com",
  },
];

function claveDemoEntorno(): string {
  const valor: unknown = import.meta.env.VITE_DEMO_PASSWORD;
  return typeof valor === "string" ? valor : "";
}

/**
 * Conservado por compatibilidad con el ruteo de `App.tsx`: detecta si la URL
 * trae parámetros de error de Auth.
 */
export function motivoDeEnlace(search: string, hash: string): "enlace_vencido" | null {
  const fuentes = [search.replace(/^\?/u, ""), hash.replace(/^#/u, "")];
  for (const fuente of fuentes) {
    if (fuente === "") continue;
    const parametros = new URLSearchParams(fuente);
    const error = parametros.get("error");
    const codigo = parametros.get("error_code");
    if (
      error !== null ||
      (codigo !== null && /expired|invalid|denied/iu.test(codigo))
    ) {
      return "enlace_vencido";
    }
  }
  return null;
}

function validarCorreo(valor: string): string | null {
  const limpio = valor.trim();
  if (limpio === "") {
    return "Escribe tu correo electrónico para iniciar sesión.";
  }
  const arroba = limpio.indexOf("@");
  if (arroba === -1) {
    return "Falta el símbolo @ en el correo electrónico.";
  }
  const local = limpio.slice(0, arroba);
  const dominio = limpio.slice(arroba + 1);
  if (local === "" || /\s/u.test(limpio)) {
    return "Revisa el correo electrónico: no puede contener espacios.";
  }
  if (dominio === "" || !dominio.includes(".") || dominio.startsWith(".") || dominio.endsWith(".")) {
    return "Falta el dominio: escribe el correo completo, por ejemplo nombre@dominio.com.";
  }
  return null;
}

function descripcionErrorAcceso(codigo: CodigoErrorClave): string {
  if (codigo === "CREDENCIALES") {
    return "El correo o la contraseña no coinciden, o la cuenta no está confirmada. No se creó ninguna sesión.";
  }
  if (codigo === "LIMITE") {
    return "Se realizaron demasiados intentos seguidos. Espera un momento antes de volver a intentar. No se creó ninguna sesión.";
  }
  if (codigo === "SIN_RED") {
    return "Se cortó la conexión con el proveedor de acceso. No se creó ninguna sesión y no se guardó nada.";
  }
  return "Falló el proveedor de acceso al iniciar sesión. No se creó ninguna sesión y no se guardó nada.";
}

export function Acceso({
  modo = "formulario",
  motivo = null,
  onEntrar,
  onSalir,
}: PropsAcceso) {
  const [correo, setCorreo] = useState("");
  const [clave, setClave] = useState("");
  const [mostrarClave, setMostrarClave] = useState(false);
  const [fase, setFase] = useState<FaseFormulario>("reposo");
  const [errorCorreo, setErrorCorreo] = useState<string | null>(null);
  const [errorClave, setErrorClave] = useState<string | null>(null);
  const [codigoError, setCodigoError] = useState<CodigoErrorClave | null>(null);
  const [motivoLocal, setMotivoLocal] = useState<MotivoAcceso>(
    () => motivo ?? motivoDeEnlace(window.location.search, window.location.hash),
  );
  const [saliendo, setSaliendo] = useState(false);
  const campoCorreoRef = useRef<HTMLInputElement | null>(null);
  const campoClaveRef = useRef<HTMLInputElement | null>(null);
  const botonEnviarRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (motivo !== null) {
      setMotivoLocal(motivo);
    }
  }, [motivo]);

  const estadoConfig = modo === "formulario" ? configuracion() : null;

  async function iniciar(destino: string, secreto: string): Promise<void> {
    setFase("enviando");
    setErrorCorreo(null);
    setErrorClave(null);
    setCodigoError(null);

    const resultado = await entrarConClave(destino, secreto);
    if (resultado.tipo === "sesion") {
      setClave("");
      setFase("reposo");
      return;
    }

    setCodigoError(resultado.codigo);
    setFase("error");
  }

  function alEnviar(evento: FormEvent<HTMLFormElement>): void {
    evento.preventDefault();
    const problemaCorreo = validarCorreo(correo);
    if (problemaCorreo !== null) {
      setErrorCorreo(problemaCorreo);
      setErrorClave(null);
      campoCorreoRef.current?.focus();
      return;
    }
    if (clave === "") {
      setErrorCorreo(null);
      setErrorClave("Escribe tu contraseña para continuar.");
      campoClaveRef.current?.focus();
      return;
    }
    void iniciar(correo, clave);
  }

  function volverAlFormulario(limpiarCampos: boolean): void {
    setMotivoLocal(null);
    setFase("reposo");
    setErrorCorreo(null);
    setErrorClave(null);
    setCodigoError(null);
    if (limpiarCampos) {
      setCorreo("");
      setClave("");
    }
    window.setTimeout(() => campoCorreoRef.current?.focus(), 0);
  }

  function usarCuentaDemo(cuenta: CuentaDemo): void {
    const secreto = claveDemoEntorno();
    setCorreo(cuenta.correo);
    setMostrarClave(false);
    setErrorCorreo(null);
    setErrorClave(null);
    setCodigoError(null);
    if (secreto !== "") {
      setClave(secreto);
      window.setTimeout(() => botonEnviarRef.current?.focus(), 0);
    } else {
      setClave("");
      window.setTimeout(() => campoClaveRef.current?.focus(), 0);
    }
  }

  async function alSalir(): Promise<void> {
    if (onSalir === undefined) return;
    setSaliendo(true);
    try {
      await onSalir();
    } finally {
      setSaliendo(false);
    }
  }

  return (
    <div className="acceso-escenario">
      <a className="skip" href="#acceso-principal">
        Saltar a la pantalla de acceso
      </a>

      <div className="acceso-split">
        <aside className="acceso-hero" aria-label="Información de la plataforma LATAM Equipaje">
          <div className="acceso-hero-top">
            <div className="acceso-hero-marca">
              <img
                src={logoOscuro}
                alt="LATAM Airlines"
                className="acceso-logo-oscuro"
              />
              <div>
                <p className="acceso-hero-nombre">
                  LATAM <span>Equipaje</span>
                </p>
                <p className="acceso-hero-ruta">Piloto académico · Ruta SCL → LIM</p>
              </div>
            </div>

            <div className="acceso-hero-copy">
              <p className="acceso-hero-eyebrow">Plataforma operativa</p>
              <h2 className="acceso-hero-titulo">
                Trazabilidad y asistencia inteligente de equipaje
              </h2>
              <p className="acceso-hero-desc">
                Seguimiento confirmado al corte, rutas óptimas A* en rampa y Copiloto documental
                sobre una única API segura.
              </p>
            </div>

            <ul className="acceso-hero-pilares">
              <li>
                <span className="pilar-punto" aria-hidden="true" />
                <div>
                  <strong>Pasajero</strong>
                  <p>Estado confirmado paso a paso y Copiloto con citas oficiales.</p>
                </div>
              </li>
              <li>
                <span className="pilar-punto" aria-hidden="true" />
                <div>
                  <strong>Operador de rampa</strong>
                  <p>Alertas priorizadas, ruta A*, decisiones humanas y auditoría ML.</p>
                </div>
              </li>
              <li>
                <span className="pilar-punto" aria-hidden="true" />
                <div>
                  <strong>Presentador</strong>
                  <p>Vista de solo lectura sin datos personales ni mutaciones.</p>
                </div>
              </li>
            </ul>
          </div>

          <p className="acceso-hero-pie">
            Autenticación con Supabase Auth · Permisos verificados por servidor (RLS)
          </p>
        </aside>

        <div className="acceso-tarjeta">
          <header className="acceso-cabecera">
            <div className="acceso-cabecera-marca">
              <img
                src={logoClaro}
                alt="LATAM"
                className="acceso-logo-claro"
              />
              <div>
                <p className="marca">
                  LATAM <span>Equipaje</span>
                </p>
                <p className="acceso-alcance">Acceso seguro · Ruta SCL–LIM</p>
              </div>
            </div>
          </header>

          <main className="acceso-cuerpo" id="acceso-principal">
            {modo === "autenticado" ? (
              <div className="acceso-bloque">
                <div>
                  <h1 className="acceso-titulo">Ya tienes una sesión abierta</h1>
                  <p className="acceso-subtitulo">Te estamos llevando a tu panel…</p>
                </div>
                <div
                  className="progreso"
                  role="progressbar"
                  aria-label="Redirigiendo al panel"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={55}
                >
                  <span />
                </div>
                <button
                  type="button"
                  className="boton-primario"
                  onClick={() => onEntrar?.()}
                >
                  Entrar ahora
                </button>
              </div>
            ) : modo === "sin_rol" ? (
              <div className="acceso-bloque">
                <div className="alerta-acceso" role="alert">
                  <strong>Tu cuenta todavía no tiene permisos</strong>
                  <p>
                    La sesión es válida, pero no hay un rol asignado a tu cuenta. Pide a quien
                    administra el piloto que te asigne uno.
                  </p>
                </div>

                <ul className="lista-roles-ayuda">
                  <li>
                    <b>Pasajero</b> ve sus propios equipajes y consulta al copiloto.
                  </li>
                  <li>
                    <b>Operador</b> gestiona las alertas y rutas de su aeropuerto.
                  </li>
                  <li>
                    <b>Presentador</b> lee alertas y estado sin datos personales.
                  </li>
                </ul>

                <button
                  type="button"
                  className="boton-quiet"
                  disabled={saliendo}
                  onClick={() => void alSalir()}
                >
                  {saliendo ? "Cerrando sesión…" : "Cerrar sesión"}
                </button>
                <p className="micro">
                  No mostramos identificadores de sesión ni tokens: no hacen falta para resolver esto.
                </p>
              </div>
            ) : estadoConfig !== null && !estadoConfig.configurado ? (
              <div className="acceso-bloque">
                <div>
                  <h1 className="acceso-titulo">Falta configurar el acceso</h1>
                  <p className="acceso-subtitulo">
                    No se puede iniciar sesión hasta definir las variables públicas del proveedor de
                    acceso en <code>web/.env</code>.
                  </p>
                </div>
                <div className="alerta-acceso" role="alert">
                  <strong>Variables pendientes</strong>
                  <ul className="lista-faltantes">
                    {estadoConfig.faltantes.map((variable) => (
                      <li key={variable}>
                        <code className="mono">{variable}</code>
                      </li>
                    ))}
                  </ul>
                </div>
                <p className="micro">
                  Copia <code>web/env.example</code> a <code>web/.env</code> y reinicia el servidor
                  de desarrollo. Nunca escribas claves privadas en el frontend.
                </p>
              </div>
            ) : motivoLocal === "sesion_vencida" ? (
              <div className="acceso-bloque">
                <div className="alerta-acceso" role="alert">
                  <strong>Tu sesión venció</strong>
                  <p>
                    Por seguridad, cerramos tu sesión anterior. Ingresa nuevamente con tu correo y
                    contraseña para continuar.
                  </p>
                </div>
                <button
                  type="button"
                  className="boton-primario"
                  onClick={() => volverAlFormulario(false)}
                >
                  Iniciar sesión de nuevo
                </button>
              </div>
            ) : fase === "error" ? (
              <div className="acceso-bloque">
                <div className="alerta-acceso" role="alert">
                  <strong>No pudimos iniciar sesión</strong>
                  <p>{descripcionErrorAcceso(codigoError ?? "PROVEEDOR")}</p>
                  <p className="micro">
                    Código <code className="mono">{codigoError ?? "PROVEEDOR"}</code> · sin traza
                    del API: el error ocurre antes de tener sesión.
                  </p>
                </div>
                <button
                  type="button"
                  className="boton-primario"
                  onClick={() => void iniciar(correo, clave)}
                >
                  Reintentar
                </button>
                <button
                  type="button"
                  className="boton-quiet"
                  onClick={() => volverAlFormulario(false)}
                >
                  Volver al formulario
                </button>
              </div>
            ) : (
              <div className="acceso-bloque">
                <div>
                  <h1 className="acceso-titulo">Iniciar sesión</h1>
                  <p className="acceso-subtitulo">
                    Ingresa con tu correo y contraseña para acceder al panel asignado a tu cuenta.
                  </p>
                </div>

                <form className="acceso-formulario" onSubmit={alEnviar} noValidate>
                  <div className="campo-acceso">
                    <label className="campo-etiqueta" htmlFor="acceso-correo">
                      Correo electrónico
                    </label>
                    <input
                      ref={campoCorreoRef}
                      id="acceso-correo"
                      className="campo-entrada"
                      name="email"
                      type="email"
                      autoComplete="email"
                      inputMode="email"
                      spellCheck={false}
                      required
                      readOnly={fase === "enviando"}
                      placeholder="nombre@dominio.com"
                      value={correo}
                      aria-invalid={errorCorreo !== null ? "true" : undefined}
                      aria-describedby={
                        errorCorreo !== null ? "acceso-ayuda acceso-error-correo" : "acceso-ayuda"
                      }
                      onChange={(evento) => {
                        setCorreo(evento.target.value);
                        if (errorCorreo !== null) setErrorCorreo(null);
                      }}
                    />
                    <p className="campo-ayuda" id="acceso-ayuda">
                      Usa el correo con el que te dieron acceso al piloto.
                    </p>
                    {errorCorreo !== null && (
                      <p className="campo-error" id="acceso-error-correo" role="alert">
                        {errorCorreo}
                      </p>
                    )}
                  </div>

                  <div className="campo-acceso">
                    <label className="campo-etiqueta" htmlFor="acceso-clave">
                      Contraseña
                    </label>
                    <div className="campo-clave-contenedor">
                      <input
                        ref={campoClaveRef}
                        id="acceso-clave"
                        className="campo-entrada campo-entrada-clave"
                        name="password"
                        type={mostrarClave ? "text" : "password"}
                        autoComplete="current-password"
                        required
                        readOnly={fase === "enviando"}
                        placeholder="Ingresa tu contraseña"
                        value={clave}
                        aria-invalid={errorClave !== null ? "true" : undefined}
                        aria-describedby={errorClave !== null ? "acceso-error-clave" : undefined}
                        onChange={(evento) => {
                          setClave(evento.target.value);
                          if (errorClave !== null) setErrorClave(null);
                        }}
                      />
                      <button
                        type="button"
                        className="boton-ver-clave"
                        disabled={fase === "enviando"}
                        aria-pressed={mostrarClave}
                        onClick={() => setMostrarClave((visible) => !visible)}
                      >
                        {mostrarClave ? "Ocultar" : "Mostrar"}
                      </button>
                    </div>
                    {errorClave !== null && (
                      <p className="campo-error" id="acceso-error-clave" role="alert">
                        {errorClave}
                      </p>
                    )}
                  </div>

                  <button
                    ref={botonEnviarRef}
                    type="submit"
                    className="boton-primario boton-acceso-enviar"
                    disabled={fase === "enviando"}
                    aria-busy={fase === "enviando" ? "true" : undefined}
                  >
                    {fase === "enviando" ? "Ingresando…" : "Iniciar sesión"}
                  </button>

                  {fase === "enviando" && (
                    <p className="micro" role="status">
                      Verificando tus credenciales con el proveedor de acceso…
                    </p>
                  )}
                </form>

                <details className="detalles-tecnicos acceso-rapido">
                  <summary>Ingreso rápido</summary>
                  <ul className="acceso-rapido-lista">
                    {CUENTAS_DEMO.map((cuenta) => (
                      <li key={cuenta.correo} className="acceso-rapido-fila">
                        <div className="acceso-rapido-info">
                          <strong>{cuenta.rol}</strong>
                          <span className="acceso-rapido-correo mono">{cuenta.correo}</span>
                          <small>{cuenta.detalle}</small>
                        </div>
                        <button
                          type="button"
                          className="boton-secundario acceso-rapido-boton"
                          disabled={fase === "enviando"}
                          aria-label={`Usar cuenta de ${cuenta.rol}`}
                          onClick={() => usarCuentaDemo(cuenta)}
                        >
                          Usar
                        </button>
                      </li>
                    ))}
                  </ul>
                </details>
              </div>
            )}
          </main>

          <footer className="acceso-pie">
            <p>Los permisos los asigna el servidor; esta pantalla no decide a qué entras.</p>
          </footer>
        </div>
      </div>
    </div>
  );
}
