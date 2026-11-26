import re
import unicodedata
from difflib import get_close_matches

import pandas as pd
import streamlit as st

# --------------------------------------------------
# CONFIG
# --------------------------------------------------
st.set_page_config(page_title="Chat Tarifas", page_icon="🚌")

ORIGEN_POR_DEFECTO = "CORDOBA"

# Palabras de la consulta que no forman parte del nombre de una localidad
PALABRAS_VACIAS = {
    "DE", "DESDE", "A", "AL", "HASTA", "HACIA", "PARA", "ENTRE", "Y", "EL", "LOS",
    "TARIFA", "TARIFAS", "PRECIO", "PRECIOS", "BOLETO", "BOLETOS", "PASAJE", "PASAJES",
    "CUANTO", "CUESTA", "SALE", "VALE", "VIAJE", "VIAJAR", "IR", "QUIERO", "QUISIERA",
    "CONSULTA", "CONSULTAR", "TRAMO", "COLECTIVO", "OMNIBUS", "MICRO", "POR", "FAVOR",
    "HOLA", "BUENAS", "BUEN", "DIA", "TARDES", "NOCHES", "ME", "QUE", "COMO", "SABER",
}


# --------------------------------------------------
# UTILIDADES
# --------------------------------------------------
def normalizar(texto):
    texto = str(texto).upper()
    texto = unicodedata.normalize("NFD", texto)
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    texto = re.sub(r"[^A-Z ]", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def normalizar_modalidad(m):
    m = normalizar(m)
    if "DIF" in m:
        return "Regular diferencial"
    if "EXPRESO" in m:
        return "Expreso"
    if m.startswith("REG") or m.startswith("CORDOBA"):
        return "Regular común"
    return m.title()


def pesos(x):
    return f"$ {x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


# --------------------------------------------------
# CARGA CSV ROBUSTA
# --------------------------------------------------
@st.cache_data
def cargar_datos():
    df = pd.read_csv(
        "tarifas_unificadas.csv",
        sep=";",
        engine="python",
        encoding="utf-8",
        on_bad_lines="skip",
    )

    df.columns = [c.strip().upper() for c in df.columns]

    obligatorias = {"ORIGEN", "DESTINO", "EMPRESA", "MODALIDAD"}
    if not obligatorias.issubset(df.columns):
        st.error("❌ El CSV debe tener ORIGEN, DESTINO, EMPRESA y MODALIDAD")
        st.stop()

    # detectar tarifa (primera columna numérica que no sea el CUIT)
    numericas = [c for c in df.select_dtypes(include="number").columns if c != "CUIT"]
    col_tarifa = numericas[0]
    df = df.rename(columns={col_tarifa: "TARIFA"})

    df["ORIGEN_N"] = df["ORIGEN"].apply(normalizar)
    df["DESTINO_N"] = df["DESTINO"].apply(normalizar)
    df["MODALIDAD_N"] = df["MODALIDAD"].apply(normalizar_modalidad)
    df["EMPRESA"] = df["EMPRESA"].astype(str).str.strip()
    return df, col_tarifa


df, NOMBRE_TARIFA = cargar_datos()
LOCALIDADES = sorted(set(df["ORIGEN_N"]) | set(df["DESTINO_N"]))
# más largas primero, para que "CRUCE LAS ACEQUIAS" gane sobre "LAS ACEQUIAS"
LOCALIDADES_POR_LARGO = sorted(LOCALIDADES, key=len, reverse=True)


# --------------------------------------------------
# INTERPRETACIÓN DE LA CONSULTA
# --------------------------------------------------
def localidades_exactas(texto):
    """Localidades que aparecen textualmente en la consulta, en orden de aparición."""
    encontradas = []
    ocupado = [False] * len(texto)
    for loc in LOCALIDADES_POR_LARGO:
        for m in re.finditer(rf"(?<![A-Z]){re.escape(loc)}(?![A-Z])", texto):
            if not any(ocupado[m.start():m.end()]):
                encontradas.append((m.start(), loc))
                for i in range(m.start(), m.end()):
                    ocupado[i] = True
    return [loc for _, loc in sorted(encontradas)]


def sin_vacias(fragmento):
    return " ".join(w for w in fragmento.split() if w not in PALABRAS_VACIAS)


def localidad_aproximada(fragmento):
    match = get_close_matches(fragmento, LOCALIDADES, n=1, cutoff=0.75)
    return match[0] if match else None


def interpretar(texto):
    """Devuelve (origen, destino, aproximado, no_reconocido). destino None si no se reconoció nada."""
    exactas = localidades_exactas(texto)
    if len(exactas) >= 2:
        return exactas[0], exactas[1], False, None

    if len(exactas) == 1:
        loc = exactas[0]
        antes, _, despues = texto.partition(loc)
        # puede haber otra localidad mal escrita antes o después de la reconocida
        no_reconocido = None
        for fragmento, va_antes in ((sin_vacias(antes), True), (sin_vacias(despues), False)):
            if fragmento:
                aprox = localidad_aproximada(fragmento)
                if aprox and aprox != loc:
                    return (aprox, loc, True, None) if va_antes else (loc, aprox, True, None)
                no_reconocido = fragmento
        return ORIGEN_POR_DEFECTO, loc, False, no_reconocido

    # ninguna exacta: separar por palabras de enlace (DE ... A ...)
    limpio = re.sub(r"^(DE|DESDE)\s+", "", texto)
    trozos = [sin_vacias(t) for t in re.split(r"\s(?:A|AL|HASTA|HACIA|PARA|Y)\s", limpio)]
    trozos = [t for t in trozos if t]
    if len(trozos) >= 2:
        o, d = localidad_aproximada(trozos[0]), localidad_aproximada(trozos[1])
        if o and d:
            return o, d, True, None
    candidato = sin_vacias(texto)
    aprox = localidad_aproximada(candidato) if candidato else None
    if aprox:
        return ORIGEN_POR_DEFECTO, aprox, True, None
    return None, None, False, None


def variantes(loc):
    """La localidad y las que la contienen (ej. LAS ACEQUIAS -> CRUCE LAS ACEQUIAS)."""
    return {loc} | {l for l in LOCALIDADES if re.search(rf"(?<![A-Z]){re.escape(loc)}(?![A-Z])", l)}


def buscar_tramo(origen, destino):
    """Tarifas del tramo en ambos sentidos, incluyendo paradas con el mismo nombre (ej. Cruce Las Acequias)."""
    o_set, d_set = variantes(origen), variantes(destino)
    ida = df[df["ORIGEN_N"].isin(o_set) & df["DESTINO_N"].isin(d_set)]
    vuelta = df[df["ORIGEN_N"].isin(d_set) & df["DESTINO_N"].isin(o_set)]
    return pd.concat([ida, vuelta])


def tabla_resultados(res):
    res = res.copy()
    res["Tramo"] = res["ORIGEN_N"].str.title() + " – " + res["DESTINO_N"].str.title()
    tabla = (
        res.groupby(["EMPRESA", "MODALIDAD_N", "Tramo"], as_index=False)
        .agg(TARIFA=("TARIFA", "min"))
        .sort_values("TARIFA")
    )
    tabla["Tarifa"] = tabla["TARIFA"].apply(pesos)
    tabla = tabla.rename(columns={"EMPRESA": "Empresa", "MODALIDAD_N": "Modalidad"})
    return tabla[["Empresa", "Modalidad", "Tramo", "Tarifa"]]


def responder(origen, destino, aviso=None):
    res = buscar_tramo(origen, destino)
    if res.empty:
        return {
            "role": "assistant",
            "content": (
                f"😕 No encontré tarifas para el tramo **{origen.title()} – {destino.title()}**.\n\n"
                "Puede que ese tramo no tenga servicio directo. Probá con otra localidad cercana o escribí "
                "el origen y el destino, por ejemplo: *Río Cuarto a Las Acequias*."
            ),
        }
    encabezado = f"🚌 **Tarifas {origen.title()} – {destino.title()}** ({NOMBRE_TARIFA.title()}):"
    if aviso:
        encabezado = f"No reconocí la localidad *{aviso.title()}*; te muestro el tramo desde Córdoba.\n\n" + encabezado
    return {
        "role": "assistant",
        "content": encabezado,
        "tabla": tabla_resultados(res),
    }


def mostrar(m):
    with st.chat_message(m["role"]):
        st.markdown(m["content"])
        if m.get("tabla") is not None:
            st.dataframe(m["tabla"], hide_index=True, width="stretch")


# --------------------------------------------------
# SESSION STATE
# --------------------------------------------------
if "mensajes" not in st.session_state:
    st.session_state.mensajes = [
        {
            "role": "assistant",
            "content": (
                "Hola 😊 Decime el tramo que querés consultar.\n\n"
                "- Solo el destino, desde Córdoba: *Río Cuarto*\n"
                "- Un tramo intermedio: *Río Cuarto a Las Acequias*"
            ),
        }
    ]

if "pendiente" not in st.session_state:
    st.session_state.pendiente = None

# --------------------------------------------------
# UI
# --------------------------------------------------
st.markdown("<h1 style='text-align:center'>🚌 Routy</h1>", unsafe_allow_html=True)

for m in st.session_state.mensajes:
    mostrar(m)

# --------------------------------------------------
# INPUT
# --------------------------------------------------
consulta = st.chat_input("Ej: Río Cuarto a Las Acequias")

if consulta:
    usuario = {"role": "user", "content": consulta}
    st.session_state.mensajes.append(usuario)
    mostrar(usuario)

    texto = normalizar(consulta)

    if st.session_state.pendiente and texto in {"SI", "S", "OK", "DALE"}:
        origen, destino = st.session_state.pendiente
        st.session_state.pendiente = None
        respuesta = responder(origen, destino)
    else:
        st.session_state.pendiente = None
        origen, destino, aproximado, no_reconocido = interpretar(texto)
        if destino is None:
            respuesta = {
                "role": "assistant",
                "content": (
                    "🤔 No pude identificar la localidad.\n\n"
                    "Probá escribir el destino o el tramo, por ejemplo:\n"
                    "- Río Cuarto\n"
                    "- Río Cuarto a Las Acequias"
                ),
            }
        elif origen == destino:
            respuesta = {
                "role": "assistant",
                "content": "El origen y el destino son la misma localidad. Decime un tramo entre dos localidades distintas.",
            }
        elif aproximado:
            st.session_state.pendiente = (origen, destino)
            respuesta = {
                "role": "assistant",
                "content": f"¿Quisiste decir **{origen.title()} – {destino.title()}**? Respondé *sí* para ver las tarifas.",
            }
        else:
            respuesta = responder(origen, destino, no_reconocido)

    st.session_state.mensajes.append(respuesta)
    mostrar(respuesta)
