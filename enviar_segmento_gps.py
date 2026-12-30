"""Envía segmentos propios a un iGPSPORT iGS630S por Bluetooth.

Uso (Windows):
    1. Instala Python 3.10 o posterior y, una sola vez, ejecuta:  py -m pip install bleak
    2. Pon los archivos .gpx o .fit en la misma carpeta que este programa.
    3. Ejecuta:  py enviar_segmento_gps.py

Cada archivo tiene que ser UN segmento, de principio a fin y en el sentido
correcto. El programa enseña los segmentos que ya tiene el GPS y después
pregunta archivo por archivo. Los enviados se mueven a la carpeta "enviados".

El tiempo a batir es el del archivo. Lo traen los .fit de segmento y los .gpx
con la hora de cada punto. Si no hay, se calcula a 10 km/h.

Privacidad: no usa internet, no guarda registros y no recoge ningún dato. Solo
se comunica por Bluetooth con el GPS. No puede borrar segmentos.

Programa no oficial, sin relación con iGPSPORT. Probado solo en un iGS630S.
"""
import asyncio
import math
import re
import struct
import sys
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

BASE = "-b5a3-f393-e0a9-e50e24dcca"
CANALES = {1: "9e", 2: "8e", 3: "7e", 4: "6e"}
ESCRITURA = {n: f"6e400002{BASE}{f}" for n, f in CANALES.items()}
AVISOS = {n: f"6e400003{BASE}{f}" for n, f in CANALES.items()}
SEGMENTOS, ARCHIVOS = 24, 21
# (servicio, operación): lista (1, 2), inicio y fin del envío (4, 5) y añadir archivo (3).
# Borrar segmentos (24, 3) no está permitido.
PERMITIDAS = {(SEGMENTOS, 1), (SEGMENTOS, 2), (SEGMENTOS, 4), (SEGMENTOS, 5), (ARCHIVOS, 3)}
MAXIMO = 50                 # límite de segmentos si el GPS no dice el suyo
NUMERO_MINIMO = 900000      # números altos, para no coincidir con los de la app
NUMERO_BASE = 900100
KMH_SIN_TIEMPO = 10
KMH_MIN, KMH_MAX = 1, 108   # fuera de aquí, el tiempo se considera un error
AVISO_ALTITUD = "al archivo le faltan altitudes; la subida no será correcta"
SALTO_MAX = 20              # metros entre dos trozos de un GPX sin dar aviso
MODELO_PROBADO = "igs630s"
FIN_NOMBRE = "_segment"


class ConexionPerdida(RuntimeError):
    """Ya no se puede seguir hablando con el GPS."""


# --- Formato de los mensajes ----------------------------------------------
def crc8(datos):
    c = 0
    for b in datos:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8C if c & 1 else c >> 1
    return c


def varint(n):
    s = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        s.append(b | (0x80 if n else 0))
        if not n:
            return bytes(s)


def consulta(servicio, op, inicio=None, fin=None):
    cuerpo = b"\x08" + varint(servicio) + b"\x10" + varint(op)
    if inicio is not None:
        rango = b"\x18" + varint(inicio) + b"\x20" + varint(fin)
        cuerpo += b"\x22" + varint(len(rango)) + rango
    cab = bytes([1, servicio, 0xFF, 0xFF, op, 0xFF, 0xFF])
    cab += len(cuerpo).to_bytes(2, "big") + bytes([crc8(cuerpo), 1]) + b"\xff" * 8
    return cab + bytes([crc8(cab)]) + cuerpo


def campos(datos):
    """Lee un mensaje protobuf y devuelve [(número, valor), ...]."""
    i, salida = 0, []

    def num():
        nonlocal i
        v = d = 0
        while True:
            b = datos[i]
            i += 1
            v |= (b & 0x7F) << d
            d += 7
            if not b & 0x80:
                return v

    while i < len(datos):
        clave = num()
        tipo = clave & 7
        if tipo == 0:
            v = num()
        elif tipo in (1, 2, 5):
            n = num() if tipo == 2 else 8 if tipo == 1 else 4
            v = datos[i:i + n]
            if len(v) != n:
                raise ValueError("mensaje cortado")
            i += n
        else:
            raise ValueError(f"tipo de campo desconocido: {tipo}")
        salida.append((clave >> 3, v))
    return salida


def mensaje_archivo(numero, nombre, datos):
    """Cabecera + longitud + descripción + archivo."""
    def texto(campo, t):
        t = t.encode("utf-8")
        return varint(campo << 3 | 2) + varint(len(t)) + t

    def entero(campo, n):
        return varint(campo << 3) + varint(n)

    desc = (entero(1, ARCHIVOS) + entero(2, 3) + entero(3, 9) + entero(4, len(datos))
            + entero(5, numero) + texto(6, nombre) + texto(7, "cnx")
            + varint(16 << 3 | 2) + b"\x02\x08\x01")
    cab = bytes([1, ARCHIVOS, 0xFF, 0xAA, 3, 0xFF, 0xFF, 0, 0, 0, 1]) + b"\xff" * 8
    return cab + bytes([crc8(cab)]) + len(desc).to_bytes(4, "big") + desc + datos


# --- Lectura de los archivos ----------------------------------------------
def metros(a, b):
    f1, f2 = math.radians(a[0]), math.radians(b[0])
    h = (math.sin((f2 - f1) / 2) ** 2
         + math.cos(f1) * math.cos(f2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2)
    return 2 * 6371000 * math.asin(math.sqrt(h))


def limpia_nombre(nombre):
    """Quita lo que no puede ir en un nombre de archivo y recorta a 59 bytes."""
    nombre = " ".join(re.sub(r'[\\/:*?"<>|_\x00-\x1f]', " ", nombre).split())
    while len(nombre.encode("utf-8")) > 59:
        nombre = nombre[:-1]
    return nombre.strip()


def lee_hora(texto):
    try:
        t = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", texto.strip()))
    except (AttributeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


def calcula_ritmo(puntos, horas):
    """Tiempo de paso por cada punto, o None si las horas no sirven.

    El total va de la primera hora a la última. Si a un punto le falta la hora,
    o no va después de la anterior, se calcula por distancia entre sus vecinos."""
    ultimo = len(puntos) - 1
    if horas[0] is None or horas[-1] is None or horas[-1] <= horas[0]:
        return None
    fijos = [0]
    for i in range(1, ultimo):
        if horas[i] is not None and horas[fijos[-1]] < horas[i] < horas[-1]:
            fijos.append(i)
    fijos.append(ultimo)
    ritmo = [0.0]
    for a, b in zip(fijos, fijos[1:]):
        acum = [0.0]
        for i in range(a, b):
            acum.append(acum[-1] + metros(puntos[i], puntos[i + 1]))
        ritmo += [horas[a] - horas[0] + (horas[b] - horas[a]) * d / acum[-1] for d in acum[1:]]
    return ritmo


def lee_gpx(ruta):
    """Devuelve (nombre, [(lat, lon, altitud), ...], segundos, ritmo, avisos).

    ritmo es el tiempo de paso por cada punto. segundos es None si el GPX no
    trae horas y 0 si las trae pero no sirven."""
    try:
        raiz = ET.parse(ruta).getroot()
    except ET.ParseError:
        raise RuntimeError("el GPX está dañado") from None

    def marca(e):
        return e.tag.rsplit("}", 1)[-1]

    def dato(e, nombre):
        return next((h.text for h in e if marca(h) == nombre and h.text), None)

    trozo, punto = ("trkseg", "trkpt") if any(marca(e) == "trkpt" for e in raiz.iter()) else ("rte", "rtept")
    puntos, horas, avisos = [], [], []
    falta_altitud, corte, salto = False, False, 0
    for e in raiz.iter():
        if marca(e) == trozo:
            corte = True
        if marca(e) != punto:
            continue
        alt = dato(e, "ele")
        falta_altitud |= alt is None
        p = (float(e.get("lat")), float(e.get("lon")), float(alt or 0))
        if puntos and corte:
            salto = max(salto, metros(puntos[-1], p))
        corte = False
        # Un punto repetido se ignora: con puntos quietos, el GPS puede perder el segmento.
        if not puntos or metros(puntos[-1], p) > 0.05:
            puntos.append(p)
            horas.append(lee_hora(dato(e, "time")))
    if len(puntos) < 2:
        raise RuntimeError("el GPX no tiene un trazado")
    if falta_altitud:
        avisos.append(AVISO_ALTITUD)
    if salto > SALTO_MAX:
        avisos.append(f"el trazado está partido y se une en línea recta (salto de {salto:.0f} m)")
    ritmo = calcula_ritmo(puntos, horas)
    segundos = round(ritmo[-1]) if ritmo else None if not any(horas) else 0
    return ruta.stem, puntos, segundos, ritmo, avisos


def lee_fit(ruta):
    """Lee un FIT de segmento. Devuelve lo mismo que lee_gpx, sin ritmo.

    Los números de mensaje y de campo son los del perfil FIT oficial:
      148 segment_id: 0 name
      149 segment_leaderboard_entry: 4 segment_time (ms)
      150 segment_point: 1 position_lat, 2 position_long, 4 altitude,
          6 enhanced_altitude (las dos con escala 5 y desplazamiento 500)"""
    b = ruta.read_bytes()
    if len(b) < 14 or b[8:12] != b".FIT":
        raise RuntimeError("no es un archivo FIT")
    i, fin = b[0], b[0] + struct.unpack_from("<I", b, 4)[0]
    if fin > len(b):
        raise RuntimeError("el FIT está cortado")
    defs, nombre, segundos, puntos, falta_altitud = {}, None, None, [], False

    def entero(x, orden):
        v = int.from_bytes(x, orden)
        return None if v == (1 << 8 * len(x)) - 1 else v

    while i < fin:
        c = b[i]
        i += 1
        if c & 0x40 and not c & 0x80:                       # definición
            orden = "big" if b[i + 1] else "little"
            tipo, n = int.from_bytes(b[i + 2:i + 4], orden), b[i + 4]
            i += 5
            lista_c = [(b[i + 3 * k], b[i + 3 * k + 1]) for k in range(n)]
            i += 3 * n
            extra = 0
            if c & 0x20:
                extra = sum(b[i + 2 + 3 * k] for k in range(b[i]))
                i += 1 + 3 * b[i]
            defs[c & 15] = (tipo, orden, lista_c, extra)
            continue
        clave = (c >> 5) & 3 if c & 0x80 else c & 15
        if clave not in defs:
            raise RuntimeError("el FIT está dañado")
        tipo, orden, lista_c, extra = defs[clave]
        v = {}
        for campo, tam in lista_c:
            v[campo] = b[i:i + tam]
            i += tam
        i += extra
        if tipo == 148 and 0 in v:                          # nombre del segmento
            nombre = v[0].split(b"\0")[0].decode("utf-8", "replace")
        elif tipo == 149 and 4 in v and segundos is None:   # primer tiempo de la lista
            t = entero(v[4], orden)
            segundos = round(t / 1000) if t else None
        elif tipo == 150 and 1 in v and 2 in v:             # punto del segmento
            la, lo = (int.from_bytes(v[k], orden, signed=True) for k in (1, 2))
            if 0x7FFFFFFF in (la, lo):
                continue
            alt = entero(v[6], orden) if 6 in v else None
            if alt is None and 4 in v:
                alt = entero(v[4], orden)
            falta_altitud |= alt is None
            alt = 0.0 if alt is None else alt / 5 - 500
            pos = entero(v[254], orden) if 254 in v else len(puntos)
            puntos.append((pos, la * 180 / 2 ** 31, lo * 180 / 2 ** 31, alt))
    if not puntos:
        raise RuntimeError("este FIT no es de un segmento (será de una salida)")
    limpios = []
    for _, *q in sorted(puntos):
        if not limpios or metros(limpios[-1], q) > 0.05:
            limpios.append(tuple(q))
    if len(limpios) < 2:
        raise RuntimeError("el FIT no tiene un trazado")
    return nombre or ruta.stem, limpios, segundos, None, [AVISO_ALTITUD] if falta_altitud else []


def tiempo_posible(distancia, segundos):
    return bool(segundos) and KMH_MIN <= distancia / segundos * 3.6 <= KMH_MAX


def prepara(ruta):
    """Lee un archivo y devuelve los datos del segmento."""
    try:
        lector = lee_fit if ruta.suffix.lower() == ".fit" else lee_gpx
        nombre, puntos, segundos, ritmo, avisos = lector(ruta)
    except (IndexError, TypeError, ValueError, struct.error):
        raise RuntimeError("el archivo está dañado") from None
    distancia = sum(metros(a, b) for a, b in zip(puntos, puntos[1:]))
    if not 500 <= distancia <= 100000:
        raise RuntimeError(f"mide {km(distancia)}; tiene que medir entre 500 m y 100 km")
    nota = ""
    if not tiempo_posible(distancia, segundos):
        motivo = "sin tiempo en el archivo" if segundos is None else "el tiempo del archivo no es válido"
        nota = f" ({motivo}, puesto a {KMH_SIN_TIEMPO} km/h)"
        segundos, ritmo = round(distancia / (KMH_SIN_TIEMPO / 3.6)), None
    return {"ruta": ruta, "nombre": limpia_nombre(nombre) or "Segmento", "puntos": puntos,
            "segundos": segundos, "ritmo": ritmo, "distancia": distancia, "nota": nota,
            "avisos": avisos}


# --- Creación del segmento ------------------------------------------------
def haz_segmento(numero, nombre, puntos, segundos, ritmo=None):
    """Hace el .cnx, con un punto por segundo.

    Avanza según el ritmo del archivo o, si no lo hay, a velocidad constante.
    En Tracks, igual que en los archivos que hace la app, el primer punto es
    absoluto, latitud y longitud van en segunda diferencia y la altitud en primera."""
    acum = ritmo
    if acum is None:
        acum = [0.0]
        for a, b in zip(puntos, puntos[1:]):
            acum.append(acum[-1] + metros(a, b))
    nuevos, j = [], 0
    for t in range(segundos + 1):
        d = acum[-1] * t / segundos
        while j < len(acum) - 2 and acum[j + 1] < d:
            j += 1
        f = min(1.0, (d - acum[j]) / (acum[j + 1] - acum[j]))
        a, b = puntos[j], puntos[j + 1]
        nuevos.append((round((a[0] + (b[0] - a[0]) * f) * 1e7),
                       round((a[1] + (b[1] - a[1]) * f) * 1e7),
                       round((a[2] + (b[2] - a[2]) * f) * 100)))

    def grados(n):
        return f"{n / 1e7:.7f}".rstrip("0").rstrip(".")

    pasos = [0]
    for a, b in zip(nuevos, nuevos[1:]):
        pasos.append(round(metros((a[0] / 1e7, a[1] / 1e7), (b[0] / 1e7, b[1] / 1e7)) * 100))
    total = sum(pasos)
    dif = [(b[0] - a[0], b[1] - a[1], b[2] - a[2]) for a, b in zip(nuevos, nuevos[1:])]
    pista = [f"{grados(nuevos[0][0])},{grados(nuevos[0][1])},{nuevos[0][2]}", "%d,%d,%d" % dif[0]]
    pista += [f"{b[0] - a[0]},{b[1] - a[1]},{b[2]}" for a, b in zip(dif, dif[1:])]
    sube = int(sum(max(0, d[2]) for d in dif) / 100)
    pos = [f"{grados(p[0])},{grados(p[1])}" for p in (nuevos[0], nuevos[1], nuevos[-1])]
    return ("\ufeff" + f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<segment>
  <head>
    <name>{escape(nombre)}</name>
    <uuid>{uuid.uuid4()}</uuid>
    <num_id>{numero}</num_id>
    <manufacturer_id>115</manufacturer_id>
    <sport>2</sport>
    <start_position>{pos[0]}</start_position>
    <second_position>{pos[1]}</second_position>
    <end_position>{pos[2]}</end_position>
    <points_num>{len(nuevos)}</points_num>
    <total_distance>{total}</total_distance>
    <total_ascent>{sube}</total_ascent>
    <grade>{int(sube / total * 1e6)}</grade>
  </head>
  <leaderboard>
    <leader_num>1</leader_num>
    <leader_index value="1">
      <name>Objetivo</name>
      <memberID>1</memberID>
      <time>{segundos}</time>
      <type>5</type>
    </leader_index>
  </leaderboard>
  <Encode>2</Encode>
  <Tracks>{";".join(pista)};</Tracks>
  <leader_time>{";".join(["0"] + ["1"] * segundos)};</leader_time>
  <point_dist>{";".join(map(str, pasos))};</point_dist>
</segment>
""").encode("utf-8")


# --- Preguntas ------------------------------------------------------------
def reloj(seg):
    h, m = divmod(seg // 60, 60)
    return f"{h}:{m:02d}:{seg % 60:02d}" if h else f"{m}:{seg % 60:02d}"


def km(distancia):
    return f"{distancia / 1000:.1f} km".replace(".", ",")


def lee_tiempo(texto):
    """45 = segundos, 6:50 = minutos y segundos, 1:05:00 = horas. None si no vale."""
    texto = texto.strip()
    if not re.fullmatch(r"[0-9]{1,5}|[0-9]{1,3}:[0-5][0-9]|[0-9]{1,2}:[0-5][0-9]:[0-5][0-9]", texto):
        return None
    seg = 0
    for parte in texto.split(":"):
        seg = seg * 60 + int(parte)
    return seg or None


async def pregunta(texto):
    return (await asyncio.to_thread(input, texto)).strip()


async def pide_nombre():
    while True:
        nombre = limpia_nombre(await pregunta("Nuevo nombre: "))
        if nombre:
            return nombre
        print("Nombre no válido")


async def pide_tiempo(distancia):
    while True:
        seg = lee_tiempo(await pregunta("Nuevo tiempo a batir (por ejemplo, 6:50 o 1:05:00): "))
        if seg is None:
            print("Tiempo no válido")
        elif not tiempo_posible(distancia, seg):
            kmh = f"{distancia / seg * 3.6:.1f}".replace(".", ",")
            print(f"Tiempo no válido: {reloj(seg)} en {km(distancia)} son {kmh} km/h de media")
        else:
            return seg


async def decide(s, nombres):
    """Enseña el segmento y pregunta. Devuelve True si hay que enviarlo."""
    while True:
        print(f"\n{s['nombre']} - Distancia: {km(s['distancia'])} - Tiempo: {reloj(s['segundos'])}{s['nota']}")
        for aviso in s["avisos"]:
            print(f"Aviso: {aviso}")
        if s["nombre"] in nombres:
            print("Aviso: el GPS ya tiene un segmento con este nombre")
        print("¿Enviar este segmento?")
        print("  S = sí   N = no   C = cambiar nombre   E = especificar otro tiempo a batir")
        while True:
            r = (await pregunta("> ")).lower()
            if r in ("s", "si", "sí"):
                return True
            if r in ("n", "no"):
                return False
            if r == "c":
                s["nombre"] = await pide_nombre()
                break
            if r == "e":
                s["segundos"], s["nota"] = await pide_tiempo(s["distancia"]), ""
                break
            print("Escribe S, N, C o E")


# --- Conversación con el GPS ----------------------------------------------
class Conversacion:
    def __init__(self, cliente):
        self.cliente = cliente
        self.buf = {n: bytearray() for n in CANALES}
        self.cola = asyncio.Queue()
        self.maximo = MAXIMO

    async def abre(self):
        # El GPS solo contesta si se escuchan los cuatro canales.
        for n, uid in AVISOS.items():
            if self.cliente.services.get_characteristic(uid) is None:
                continue
            try:
                await self.cliente.start_notify(uid, lambda _c, d, n=n: self.recibe(n, d))
            except Exception as error:
                print(f"Aviso: no se pudo abrir el canal {n}: {error}")

    def recibe(self, canal, datos):
        buf = self.buf[canal]
        buf += datos
        while len(buf) >= 20:
            cab = bytes(buf[:20])
            if cab[0] not in (1, 2, 3) or crc8(cab[:19]) != cab[19]:
                del buf[0]                  # buscar el inicio de un mensaje válido
                continue
            largo = int.from_bytes(cab[7:9], "big") if cab[0] == 1 else 0
            if len(buf) < 20 + largo:
                return
            cuerpo = bytes(buf[20:20 + largo])
            del buf[:20 + largo]
            self.cola.put_nowait((cab, cuerpo))

    async def escribe(self, canal, datos):
        car = self.cliente.services.get_characteristic(ESCRITURA[canal])
        if car is None:
            raise RuntimeError("este aparato no admite segmentos por Bluetooth")
        con_respuesta = "write-without-response" not in car.properties
        trozo = max(20, (getattr(self.cliente, "mtu_size", 23) or 23) - 3)
        for i in range(0, len(datos), trozo):
            try:
                await asyncio.wait_for(
                    self.cliente.write_gatt_char(car, datos[i:i + trozo], response=con_respuesta), 10)
            except asyncio.TimeoutError:
                raise ConexionPerdida("el GPS ha dejado de recibir datos") from None
            await asyncio.sleep(0.01)

    async def pide(self, servicio, op, *rango, bruto=None, espera=12):
        """Manda un mensaje por el canal 4 y devuelve los campos de la respuesta."""
        if (servicio, op) not in PERMITIDAS:
            raise ValueError("operación no permitida")
        while not self.cola.empty():
            self.cola.get_nowait()
        await self.escribe(4, bruto or consulta(servicio, op, *rango))

        async def aguarda():
            while True:
                c, dato = await self.cola.get()
                if c[1] != servicio or c[4] != op:
                    continue                # otro mensaje del GPS
                if c[0] == 1:
                    return campos(dato)
                if c[7] != 0:
                    raise RuntimeError(f"el GPS lo ha rechazado (código {c[7]})")
                if (servicio, op) not in ((SEGMENTOS, 1), (SEGMENTOS, 2)):
                    return []

        try:
            return await asyncio.wait_for(aguarda(), espera)
        except asyncio.TimeoutError:
            raise RuntimeError("el GPS no ha contestado a tiempo") from None


async def lista(conv):
    """Devuelve {número: nombre} de los segmentos que tiene el GPS."""
    respuesta = await conv.pide(SEGMENTOS, 1)
    datos = next((dict(campos(v)) for n, v in respuesta if n == 4), {})
    total, por_vez = datos.get(1, 0), datos.get(2, 0) or 1
    conv.maximo = datos.get(5) or MAXIMO
    salida = {}
    for ini in range(0, total, por_vez):
        fin = ini + por_vez - 1 if ini + por_vez <= total else total
        for n, v in await conv.pide(SEGMENTOS, 2, ini, fin):
            if n == 3:
                s = dict(campos(v))
                salida[s.get(3)] = s.get(1, b"").decode("utf-8", "replace").removesuffix(FIN_NOMBRE)
    if len(salida) != total:
        raise RuntimeError(f"el GPS dice {total} segmentos, pero ha mandado {len(salida)}")
    return salida


async def envia(conv, numero, nombre, datos):
    """Inicio, archivo y fin. Si el archivo falla, manda igualmente el fin."""
    await conv.pide(SEGMENTOS, 4)
    try:
        await conv.pide(ARCHIVOS, 3, bruto=mensaje_archivo(numero, nombre + FIN_NOMBRE, datos), espera=60)
    except ConexionPerdida:
        raise
    except BaseException:                   # también si se cancela el programa
        try:
            await conv.pide(SEGMENTOS, 5)
        except Exception:
            pass                            # importa el primer error
        raise
    await conv.pide(SEGMENTOS, 5)


async def envia_entero(*args):
    """Como envia, pero con Ctrl+C acaba el envío en curso antes de salir."""
    tarea = asyncio.ensure_future(envia(*args))
    try:
        await asyncio.shield(tarea)
    except asyncio.CancelledError:
        print("\nTerminando el envío en curso antes de salir...")
        await asyncio.wait([tarea])
        if not tarea.cancelled() and tarea.exception() is None:
            print("Ese segmento se ha enviado, pero su archivo sigue en la carpeta.")
        raise


async def envia_y_comprueba(conv, *segmento):
    """Envía y devuelve la lista nueva. Lo que cuenta es que el segmento esté en ella:
    puede haber llegado aunque se pierda la confirmación."""
    fallo = None
    try:
        await envia_entero(conv, *segmento)
    except ConexionPerdida:
        raise
    except Exception as error:
        fallo = error
    for intento in (1, 2):
        await asyncio.sleep(1)
        try:
            en_gps = await lista(conv)
            break
        except Exception:
            if intento == 2:
                raise fallo or RuntimeError(
                    "enviado, pero no se ha podido comprobar; mira si está en el GPS antes de repetirlo") from None
    if segmento[0] not in en_gps:
        raise fallo or RuntimeError("el segmento no aparece en el GPS")
    return en_gps


async def busca():
    from bleak import BleakScanner
    print("Buscando el GPS (15 segundos)...")
    vistos = await BleakScanner.discover(timeout=15, return_adv=True)
    for disp, adv in vistos.values():
        nombre = adv.local_name or disp.name or ""
        if nombre.lower().startswith(("igs", "igpsport")):
            print(f"Encontrado: {nombre}")
            if MODELO_PROBADO not in nombre.lower():
                print("Aviso: este programa solo se ha probado en el iGS630S.")
                if (await pregunta("¿Seguir de todos modos? (S/N) ")).lower() not in ("s", "si", "sí"):
                    return None
            print("Conectando...")
            return disp
    print("GPS no encontrado. Comprueba que esté encendido y sin cable USB, y apaga el Bluetooth del móvil.")
    return None


# --- Programa -------------------------------------------------------------
def archivos():
    if len(sys.argv) > 1:
        rutas = [Path(a).resolve() for a in sys.argv[1:]]
    else:
        rutas = sorted(Path(__file__).resolve().parent.iterdir(), key=lambda r: r.name.lower())
    return [r for r in rutas if r.is_file() and r.suffix.lower() in (".gpx", ".fit")]


def mueve(ruta):
    """Pasa el archivo a "enviados", sin pisar otro que se llame igual."""
    try:
        carpeta = ruta.parent / "enviados"
        carpeta.mkdir(exist_ok=True)
        destino, n = carpeta / ruta.name, 1
        while destino.exists():
            n += 1
            destino = carpeta / f"{ruta.stem} ({n}){ruta.suffix}"
        ruta.rename(destino)
    except OSError as error:
        print(f"Aviso: no se pudo mover el archivo a «enviados»: {error.strerror or error}")


async def principal():
    from bleak import BleakClient
    disp = await busca()
    if not disp:
        return
    async with BleakClient(disp, timeout=40) as cliente:
        conv = Conversacion(cliente)
        await conv.abre()
        await asyncio.sleep(1)
        en_gps = await lista(conv)
        print(f"\nSegmentos en el GPS: {len(en_gps)}")
        for nombre in sorted(en_gps.values(), key=str.lower):
            print(f"  {nombre}")

        rutas = archivos()
        if not rutas:
            print("\nNo hay archivos .gpx ni .fit en la carpeta.")
            return
        numero = max([NUMERO_BASE] + [n for n in en_gps if n >= NUMERO_MINIMO])
        enviados, fallidos, no_enviados = [], [], []
        for i, ruta in enumerate(rutas):
            if len(en_gps) >= conv.maximo:
                print(f"\nEl GPS ya tiene {len(en_gps)} segmentos y el máximo es {conv.maximo}. No se envían más.")
                no_enviados += [r.name for r in rutas[i:]]
                break
            try:
                s = prepara(ruta)
            except (RuntimeError, OSError) as error:
                print(f"\n{ruta.name}: no se puede usar: {error}")
                fallidos.append(ruta.name)
                continue
            if not await decide(s, set(en_gps.values())):
                no_enviados.append(s["nombre"])
                continue
            numero += 1
            print("Enviando...")
            try:
                if not cliente.is_connected:
                    raise ConexionPerdida("no hay conexión")
                datos = haz_segmento(numero, s["nombre"], s["puntos"], s["segundos"], s["ritmo"])
                en_gps = await envia_y_comprueba(conv, numero, s["nombre"], datos)
            except Exception as error:
                print(f"ERROR: {error or type(error).__name__}")
                fallidos.append(s["nombre"])
                if isinstance(error, ConexionPerdida) or not cliente.is_connected:
                    print("Se ha perdido la conexión con el GPS. Vuelve a ejecutar el programa.")
                    no_enviados += [r.name for r in rutas[i + 1:]]
                    break
                continue
            print("Enviado: ya está en el GPS.")
            enviados.append(s["nombre"])
            mueve(ruta)

        print("\nRESUMEN")
        for titulo, nombres in (("Enviados", enviados), ("No enviados", no_enviados), ("Con error", fallidos)):
            print(f"  {titulo}: {len(nombres)}" + (f" ({', '.join(nombres)})" if nombres else ""))
        print(f"  Segmentos en el GPS: {len(en_gps)}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        asyncio.run(principal())
    except ModuleNotFoundError:
        print("Falta un componente. Ejecuta una vez: py -m pip install bleak")
    except KeyboardInterrupt:
        print("Cancelado.")
    except Exception as error:
        print(f"ERROR: {error or type(error).__name__}")
    if sys.stdin and sys.stdin.isatty():
        input("\nPulsa Intro para cerrar.")
