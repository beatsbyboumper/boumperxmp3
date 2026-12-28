import threading
import time
import os
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import yt_dlp


# ==========================================
# EXCEPCIÓN PARA DETENER PLAYLISTS
# ==========================================
class DescargaDetenida(BaseException):
    """Hereda de BaseException para que ignoreerrors de yt-dlp nunca la capture."""
    pass


# ==========================================
# RUTAS SEGURAS PARA SCRIPT Y PYINSTALLER
# ==========================================
def obtener_carpeta_app():
    """Devuelve la carpeta real del .exe (o del .py) para descargas y cookies.txt."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def obtener_carpeta_ffmpeg():
    """Busca ffmpeg.exe embebido en PyInstaller (_MEIPASS) o junto al ejecutable."""
    rutas = []
    if hasattr(sys, "_MEIPASS"):
        rutas.append(sys._MEIPASS)
    rutas.append(obtener_carpeta_app())

    for carpeta in rutas:
        if os.path.exists(os.path.join(carpeta, "ffmpeg.exe")):
            return carpeta
    return None


CARPETA_APP = obtener_carpeta_app()
CARPETA_DESCARGAS = os.path.join(CARPETA_APP, "descargados")
RUTA_COOKIES_TXT = os.path.join(CARPETA_APP, "cookies.txt")
os.makedirs(CARPETA_DESCARGAS, exist_ok=True)


def preparar_entorno_js():
    """Agrega rutas comunes de Deno/Node (y carpeta del .exe/_MEIPASS) al PATH."""
    candidatas = [CARPETA_APP]
    if hasattr(sys, "_MEIPASS"):
        candidatas.append(sys._MEIPASS)

    home = os.path.expanduser("~")
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")

    candidatas.extend([
        os.path.join(home, ".deno", "bin"),
        os.path.join(local_app, "Microsoft", "WinGet", "Links"),
        os.path.join(prog_files, "nodejs"),
        os.path.join(home, ".bun", "bin"),
    ])

    path_actual = os.environ.get("PATH", "")
    partes = [p for p in path_actual.split(os.pathsep) if p]
    nuevas = [c for c in candidatas if c and os.path.isdir(c) and c not in partes]
    if nuevas:
        os.environ["PATH"] = os.pathsep.join(nuevas + partes)


def tiene_runtime_js():
    return any(shutil.which(cmd) for cmd in ("deno", "node", "bun"))


preparar_entorno_js()


# ==========================================
# UTILIDADES PARA YT-DLP SIN CONSOLA
# ==========================================
def limpiar_ansi(texto):
    return re.sub(r"\x1b\[[0-9;]*m", "", str(texto)).strip()


class AppLogger:
    """Captura errores y muestra la fase exacta de conexión sin usar consola."""
    def __init__(self, on_video_error=None, on_status=None):
        self.errores = []
        self.on_video_error = on_video_error
        self.on_status = on_status
        self._ultimo_estado = ""

    def _notificar(self, texto):
        if self.on_status and texto != self._ultimo_estado:
            self._ultimo_estado = texto
            self.on_status(texto)

    def debug(self, msg):
        texto = str(msg)
        if "Extracting cookies" in texto:
            self._notificar("Leyendo cookies del navegador...")
        elif "Downloading webpage" in texto or "Downloading tv" in texto:
            self._notificar("Consultando datos del video...")
        elif "Solving JS" in texto or "n challenge" in texto or "player" in texto:
            self._notificar("Resolviendo JS de YouTube (Deno)...")
        elif "Downloading playlist" in texto or "Downloading API JSON" in texto:
            self._notificar("Cargando lista de temas...")

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        limpio = limpiar_ansi(msg)
        self.errores.append(limpio)
        if self.on_video_error:
            self.on_video_error(limpio)


def abrir_carpeta_descargas():
    os.makedirs(CARPETA_DESCARGAS, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(CARPETA_DESCARGAS)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", CARPETA_DESCARGAS])
    else:
        subprocess.Popen(["xdg-open", CARPETA_DESCARGAS])


def revelar_archivo(ruta):
    if ruta and os.path.exists(ruta):
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(ruta)])
            return
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", ruta])
            return
    abrir_carpeta_descargas()


# ==========================================
# PALETA DE COLORES (BOUMPER X - VIOLETA)
# ==========================================
BG_COLOR = "#121212"          # Negro claro, casi llegando a negro
SURFACE_COLOR = "#1B1B1F"     # Superficie oscura para botones y controles
CARD_BG = "#17171B"           # Fondo de la lista de descargas
BORDER_SUBTLE = "#2B2538"     # Borde fino con tinte violeta
VIOLET = "#9D4EDD"            # Violeta principal
VIOLET_HOVER = "#B16AE8"      # Violeta claro para hover
VIOLET_SOFT = "#C77DFF"       # Violeta suave para detalles y texto activo
VIOLET_INPUT = "#6A1B9A"      # Violeta intenso legible sobre fondo blanco
VIOLET_SELECT = "#2E1C47"     # Fila seleccionada en la lista
RED_STOP = "#A62626"          # Rojo sobrio para botón PARAR
RED_STOP_HOVER = "#C93434"
SUCCESS = "#4ADE80"           # Verde suave para tema completado
ERROR_TEXT = "#F87171"        # Rojo suave para tema omitido
WHITE = "#FFFFFF"
MUTED = "#8E8E9A"

NAVEGADORES_MAP = {
    "Firefox (recomendado)": "firefox",
    "Chrome": "chrome",
    "Edge": "edge",
    "Brave": "brave",
    "Opera": "opera",
}

OPCIONES_COOKIES = [
    "Firefox (recomendado)",
    "Automático",
    "Archivo cookies.txt",
    "Chrome",
    "Edge",
    "Brave",
    "Opera",
    "Sin cookies (clientes alt.)",
]
CLIENTS_CON_COOKIES = {}


evento_detener = threading.Event()
contador_lote = 0
filas_descarga = {}   # clave_unica -> item_id en Treeview
rutas_descarga = {}   # item_id -> ruta final del mp3
total_sesion = 0


# ==========================================
# GESTIÓN DE LA LISTA DE DESCARGAS
# ==========================================
def actualizar_contador_lista():
    texto = f"{total_sesion} tema" if total_sesion == 1 else f"{total_sesion} temas"
    contador_lista_label.config(text=texto)


def upsert_fila_lista(clave, estado, titulo, tag, ruta=None):
    if clave in filas_descarga and lista_descargas.exists(filas_descarga[clave]):
        item_id = filas_descarga[clave]
        lista_descargas.item(item_id, values=(estado, titulo), tags=(tag,))
    else:
        item_id = lista_descargas.insert("", "end", values=(estado, titulo), tags=(tag,))
        filas_descarga[clave] = item_id

    if ruta:
        rutas_descarga[item_id] = ruta
    lista_descargas.see(item_id)


def limpiar_lista():
    global total_sesion
    for item in lista_descargas.get_children():
        lista_descargas.delete(item)
    filas_descarga.clear()
    rutas_descarga.clear()
    total_sesion = 0
    actualizar_contador_lista()


def abrir_tema_seleccionado(event):
    seleccion = lista_descargas.selection()
    if not seleccion:
        return
    ruta = rutas_descarga.get(seleccion[0])
    revelar_archivo(ruta)


# ==========================================
# LÓGICA DE DESCARGA (EN HILO SEPARADO)
# ==========================================
def actualizar_ui(texto, progreso=None):
    estado_label.config(text=texto)
    if progreso is not None:
        barra_progreso["value"] = progreso


def finalizar_ui(habilitar=True):
    if habilitar:
        descargar_btn.config(state="normal", text="DESCARGAR MP3")
        parar_btn.config(state="disabled", text="PARAR", bg=SURFACE_COLOR, fg=MUTED)
        url_input.config(state="normal")
        menu_cookies.config(state="normal")
    else:
        descargar_btn.config(state="disabled", text="DESCARGANDO...")
        parar_btn.config(state="normal", text="PARAR", bg=RED_STOP, fg=WHITE)
        url_input.config(state="disabled")
        menu_cookies.config(state="disabled")


def construir_intentos(modo_cookie):
    if modo_cookie == "Archivo cookies.txt":
        if not os.path.exists(RUTA_COOKIES_TXT):
            raise FileNotFoundError(
                f"No se encontró 'cookies.txt' en:\n{CARPETA_APP}\n\n"
                "Exportalo con tu navegador y dejalo junto al programa."
            )
        return [("cookies.txt", {"cookiefile": RUTA_COOKIES_TXT, **CLIENTS_CON_COOKIES})]

    if modo_cookie in NAVEGADORES_MAP:
        nav = NAVEGADORES_MAP[modo_cookie]
        return [(modo_cookie, {"cookiesfrombrowser": (nav,), **CLIENTS_CON_COOKIES})]

    if modo_cookie == "Sin cookies (clientes alt.)":
        return [
            ("cliente android_vr", {"extractor_args": {"youtube": {"player_client": ["android_vr"]}}}),
            ("cliente tv", {"extractor_args": {"youtube": {"player_client": ["tv"]}}}),
            ("cliente ios", {"extractor_args": {"youtube": {"player_client": ["ios"]}}}),
            ("sin cookies", {}),
        ]

    intentos = []
    if os.path.exists(RUTA_COOKIES_TXT):
        intentos.append(("cookies.txt", {"cookiefile": RUTA_COOKIES_TXT, **CLIENTS_CON_COOKIES}))
    for nav in ("firefox", "chrome", "edge", "brave", "opera"):
        intentos.append((nav, {"cookiesfrombrowser": (nav,), **CLIENTS_CON_COOKIES}))
    for cliente in ("android_vr", "tv", "ios"):
        intentos.append((f"cliente {cliente}", {"extractor_args": {"youtube": {"player_client": [cliente]}}}))
    intentos.append(("sin cookies", {}))
    return intentos


def proceso_descarga(url, modo_cookie, lote_id):
    preparar_entorno_js()
    temas_guardados = [0]
    temas_omitidos = [0]

    def filtro_detener(info, *args, **kwargs):
        if evento_detener.is_set():
            raise DescargaDetenida()
        return None

    ultimo_tick = [0.0]

    def progreso_hook(d):
        if evento_detener.is_set():
            raise DescargaDetenida()

        info = d.get("info_dict") or {}
        vid = info.get("id") or info.get("title") or "tema"
        clave = f"{lote_id}_{vid}"
        titulo = info.get("title") or vid

        if d["status"] == "downloading":
            ahora = time.monotonic()
            if ahora - ultimo_tick[0] < 0.2:
                return
            ultimo_tick[0] = ahora

            vel = d.get("speed")
            if vel:
                vel_txt = f" · {vel / 1_048_576:.1f} MB/s" if vel >= 1_048_576 else f" · {vel / 1024:.0f} KB/s"
            else:
                vel_txt = ""

            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            descargado = d.get("downloaded_bytes", 0)
            if total:
                porcentaje = min((descargado / total) * 100, 100)
                badge = f"↓ {porcentaje:.0f}%"
                app.after(
                    0,
                    lambda c=clave, b=badge, t=titulo, p=porcentaje, v=vel_txt: (
                        upsert_fila_lista(c, b, t, "bajando"),
                        actualizar_ui(f"Descargando: {t[:34]} ({p:.0f}%{v})", p),
                    ),
                )
            else:
                app.after(
                    0,
                    lambda c=clave, t=titulo, v=vel_txt: (
                        upsert_fila_lista(c, "↓ ...", t, "bajando"),
                        actualizar_ui(f"Descargando: {t[:34]}...{v}", None),
                    ),
                )
        elif d["status"] == "finished":
            ultimo_tick[0] = 0.0
            app.after(
                0,
                lambda c=clave, t=titulo: (
                    upsert_fila_lista(c, "⚙ MP3", t, "convirtiendo"),
                    actualizar_ui(f"Convirtiendo a MP3: {t[:40]}", 100),
                ),
            )

    def postprocessor_hook(d):
        if d.get("status") == "finished" and d.get("postprocessor") == "FFmpegExtractAudio":
            info = d.get("info_dict") or {}
            vid = info.get("id") or info.get("title") or f"ok_{temas_guardados[0]}"
            clave = f"{lote_id}_{vid}"
            titulo = info.get("title") or vid

            ruta = info.get("filepath") or info.get("_filename")
            if ruta and not ruta.lower().endswith(".mp3"):
                posible_mp3 = os.path.splitext(ruta)[0] + ".mp3"
                if os.path.exists(posible_mp3):
                    ruta = posible_mp3

            temas_guardados[0] += 1

            def marcar_listo(c=clave, t=titulo, r=ruta):
                global total_sesion
                total_sesion += 1
                upsert_fila_lista(c, "✓ Listo", t, "listo", ruta=r)
                actualizar_contador_lista()
                actualizar_ui(f"Guardado: {t[:42]}", 100)

            app.after(0, marcar_listo)

            if evento_detener.is_set():
                raise DescargaDetenida()

    try:
        app.after(0, lambda: actualizar_ui("Conectando con YouTube...", 5))

        intentos = construir_intentos(modo_cookie)
        es_unico_intento = len(intentos) == 1
        errores_globales = []

        for nombre, extra in intentos:
            if evento_detener.is_set():
                raise DescargaDetenida()

            def al_fallar_video(msg_error):
                if es_unico_intento or temas_guardados[0] > 0:
                    m = re.search(r"\[youtube\]\s+([A-Za-z0-9_-]+):\s*(.+)", msg_error)
                    if m:
                        vid_err, motivo = m.group(1), m.group(2)
                        motivo_corto = motivo.split(".")[0][:48]
                        clave_err = f"{lote_id}_err_{vid_err}"
                        temas_omitidos[0] += 1
                        app.after(
                            0,
                            lambda c=clave_err, v=vid_err, mot=motivo_corto: upsert_fila_lista(
                                c, "✕ Omitido", f"{v} — {mot}", "error"
                            ),
                        )

            logger = AppLogger(
                on_video_error=al_fallar_video,
                on_status=lambda s: app.after(0, lambda txt=s: actualizar_ui(txt)),
            )

            opciones = {
                "format": "bestaudio[protocol=https]/bestaudio/best",
                "source_address": "0.0.0.0",
                "lazy_playlist": True,
                "cachedir": os.path.join(CARPETA_APP, ".yt_cache"),
                "remote_components": ["ejs:github"],  # <-- Volver a agregar esta línea
                "concurrent_fragment_downloads": 8,
                "socket_timeout": 15,
                "outtmpl": os.path.join(CARPETA_DESCARGAS, "%(title)s.%(ext)s"),
                "noplaylist": False,
                "ignoreerrors": "only_download",
                "windowsfilenames": True,
                "quiet": True,
                "no_warnings": True,
                "logger": logger,
                "match_filter": filtro_detener,
                "progress_hooks": [progreso_hook],
                "postprocessor_hooks": [postprocessor_hook],
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }],
                "postprocessor_args": ["-compression_level", "7"],
            }

            carpeta_ffmpeg = obtener_carpeta_ffmpeg()
            if carpeta_ffmpeg:
                opciones["ffmpeg_location"] = carpeta_ffmpeg

            try:
                with yt_dlp.YoutubeDL({**opciones, **extra}) as ydl:
                    ydl.download([url])

                if temas_guardados[0] > 0:
                    errores_globales.clear()
                    break

                if logger.errores:
                    errores_globales.append((nombre, logger.errores[-1]))
                else:
                    break
            except DescargaDetenida:
                raise
            except Exception as err:
                errores_globales.append((nombre, limpiar_ansi(err)))

        if temas_guardados[0] == 0 and errores_globales:
            nombre_err, detalle_err = errores_globales[0]
            if "Requested format is not available" in detalle_err and not tiene_runtime_js():
                detalle_err += (
                    "\n\nFalta motor JS para YouTube (EJS). Ejecutá en tu terminal:\n"
                    "winget install DenoLand.Deno\n"
                    'python3 -m pip install -U "yt-dlp[default]"'
                )
            raise RuntimeError(f"[{nombre_err}] {detalle_err}")

        def on_success():
            total = temas_guardados[0]
            omit = temas_omitidos[0]
            if omit > 0:
                msg = f"Listo: {total} MP3 guardado(s), {omit} omitido(s)."
            elif total > 1:
                msg = f"Listo: {total} temas descargados."
            else:
                msg = "MP3 descargado correctamente."
            actualizar_ui(msg, 100)
            url_input.delete(0, tk.END)
            finalizar_ui(True)

        app.after(0, on_success)

    except DescargaDetenida:
        def on_stopped():
            total = temas_guardados[0]
            actualizar_ui(f"Detenido. Temas guardados en este lote: {total}.", 0)
            finalizar_ui(True)

        app.after(0, on_stopped)

    except Exception as e:
        mensaje_error = limpiar_ansi(e)

        def on_error():
            actualizar_ui("Error en la descarga.", 0)
            finalizar_ui(True)
            messagebox.showerror("BOUMPER X — Error", mensaje_error)

        app.after(0, on_error)


def iniciar_descarga(event=None):
    global contador_lote
    if descargar_btn["state"] == "disabled":
        return

    url = url_input.get().strip()
    if not url:
        messagebox.showwarning("BOUMPER X", "Ingresá un enlace de YouTube primero.")
        return

    contador_lote += 1
    evento_detener.clear()
    finalizar_ui(False)
    barra_progreso["value"] = 0
    modo_cookie = cookie_var.get()
    threading.Thread(
        target=proceso_descarga,
        args=(url, modo_cookie, contador_lote),
        daemon=True,
    ).start()


def detener_descarga():
    if not evento_detener.is_set():
        evento_detener.set()
        parar_btn.config(state="disabled", text="PARANDO...")
        actualizar_ui("Deteniendo descarga...")


# ==========================================
# INTERFAZ GRÁFICA
# ==========================================
app = tk.Tk()
app.title("BOUMPER X")
app.geometry("630x540")
app.minsize(580, 480)
app.configure(bg=BG_COLOR)

style = ttk.Style()
style.theme_use("clam")

# Barra de progreso violeta
style.configure(
    "Violet.Horizontal.TProgressbar",
    troughcolor="#221E2B",
    background=VIOLET,
    bordercolor=BG_COLOR,
    lightcolor=VIOLET,
    darkcolor=VIOLET,
    thickness=6,
)

# Tabla/Lista de descargas oscura con acentos violetas
style.configure(
    "Downloads.Treeview",
    background=CARD_BG,
    fieldbackground=CARD_BG,
    foreground=WHITE,
    rowheight=28,
    borderwidth=0,
    relief="flat",
    font=("Segoe UI", 9),
)
style.map(
    "Downloads.Treeview",
    background=[("selected", VIOLET_SELECT)],
    foreground=[("selected", WHITE)],
)
style.configure(
    "Downloads.Treeview.Heading",
    background=SURFACE_COLOR,
    foreground=MUTED,
    relief="flat",
    borderwidth=0,
    font=("Segoe UI", 8, "bold"),
)
style.map(
    "Downloads.Treeview.Heading",
    background=[("active", SURFACE_COLOR)],
)

style.configure(
    "Violet.Vertical.TScrollbar",
    background="#2A2438",
    troughcolor=CARD_BG,
    bordercolor=CARD_BG,
    arrowcolor=VIOLET_SOFT,
    relief="flat",
    width=10,
)
style.map(
    "Violet.Vertical.TScrollbar",
    background=[("active", VIOLET)],
)

contenedor = tk.Frame(app, bg=BG_COLOR, padx=36, pady=24)
contenedor.pack(fill="both", expand=True)

# Título "BOUMPER X" en blanco y violeta
frame_titulo = tk.Frame(contenedor, bg=BG_COLOR)
frame_titulo.pack(pady=(0, 6))

tk.Label(
    frame_titulo,
    text="BOUMPER ",
    fg=WHITE,
    bg=BG_COLOR,
    font=("Segoe UI", 24, "bold"),
).pack(side="left")

tk.Label(
    frame_titulo,
    text="X",
    fg=VIOLET,
    bg=BG_COLOR,
    font=("Segoe UI", 24, "bold"),
).pack(side="left")

tk.Frame(contenedor, bg=VIOLET, height=2, width=160).pack(pady=(0, 20))

# Input blanco con texto y borde violeta
tk.Label(
    contenedor,
    text="ENLACE DE YOUTUBE",
    fg=MUTED,
    bg=BG_COLOR,
    font=("Segoe UI", 8, "bold"),
).pack(anchor="w", pady=(0, 6))

borde_input = tk.Frame(contenedor, bg=VIOLET, padx=1, pady=1)
borde_input.pack(fill="x")

fondo_input = tk.Frame(borde_input, bg=WHITE, padx=10, pady=8)
fondo_input.pack(fill="x")

url_input = tk.Entry(
    fondo_input,
    bg=WHITE,
    fg=VIOLET_INPUT,
    insertbackground=VIOLET_INPUT,
    selectbackground=VIOLET,
    selectforeground=WHITE,
    font=("Segoe UI", 11, "bold"),
    bd=0,
    highlightthickness=0,
)
url_input.pack(fill="x")
url_input.bind("<Return>", iniciar_descarga)
url_input.focus_set()

# Selector de cookies
fila_cookies = tk.Frame(contenedor, bg=BG_COLOR)
fila_cookies.pack(fill="x", pady=(14, 16))

tk.Label(
    fila_cookies,
    text="SESIÓN / COOKIES:",
    fg=MUTED,
    bg=BG_COLOR,
    font=("Segoe UI", 8, "bold"),
).pack(side="left")

cookie_default = "Archivo cookies.txt" if os.path.exists(RUTA_COOKIES_TXT) else "Firefox (recomendado)"
cookie_var = tk.StringVar(value=cookie_default)

menu_cookies = tk.OptionMenu(fila_cookies, cookie_var, *OPCIONES_COOKIES)
menu_cookies.config(
    bg=SURFACE_COLOR,
    fg=VIOLET_SOFT,
    activebackground="#262033",
    activeforeground=WHITE,
    font=("Segoe UI", 9, "bold"),
    relief="flat",
    highlightthickness=1,
    highlightbackground=BORDER_SUBTLE,
    bd=0,
    width=23,
    cursor="hand2",
)
menu_cookies["menu"].config(
    bg=SURFACE_COLOR,
    fg=WHITE,
    activebackground=VIOLET,
    activeforeground=WHITE,
    font=("Segoe UI", 9),
    bd=0,
)
menu_cookies.pack(side="right")

# Botones de acción: DESCARGAR MP3 | PARAR | CARPETA
fila_botones = tk.Frame(contenedor, bg=BG_COLOR)
fila_botones.pack(fill="x", pady=(0, 16))

descargar_btn = tk.Button(
    fila_botones,
    text="DESCARGAR MP3",
    command=iniciar_descarga,
    bg=VIOLET,
    fg=WHITE,
    activebackground=VIOLET_HOVER,
    activeforeground=WHITE,
    disabledforeground="#D1B3F5",
    font=("Segoe UI", 10, "bold"),
    relief="flat",
    bd=0,
    padx=18,
    pady=10,
    cursor="hand2",
)
descargar_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))

parar_btn = tk.Button(
    fila_botones,
    text="PARAR",
    command=detener_descarga,
    state="disabled",
    bg=SURFACE_COLOR,
    fg=MUTED,
    activebackground=RED_STOP_HOVER,
    activeforeground=WHITE,
    disabledforeground="#555562",
    font=("Segoe UI", 10, "bold"),
    relief="flat",
    bd=0,
    highlightthickness=1,
    highlightbackground=BORDER_SUBTLE,
    padx=16,
    pady=10,
    cursor="hand2",
)
parar_btn.pack(side="left", padx=(0, 8))

carpeta_btn = tk.Button(
    fila_botones,
    text="CARPETA",
    command=abrir_carpeta_descargas,
    bg=SURFACE_COLOR,
    fg=WHITE,
    activebackground="#262033",
    activeforeground=VIOLET_SOFT,
    font=("Segoe UI", 10, "bold"),
    relief="flat",
    bd=0,
    highlightthickness=1,
    highlightbackground=BORDER_SUBTLE,
    padx=16,
    pady=10,
    cursor="hand2",
)
carpeta_btn.pack(side="right")

# Barra de progreso y estado
barra_progreso = ttk.Progressbar(
    contenedor,
    style="Violet.Horizontal.TProgressbar",
    orient="horizontal",
    mode="determinate",
    maximum=100,
)
barra_progreso.pack(fill="x", pady=(0, 6))

texto_inicial = (
    "Listo para descargar"
    if tiene_runtime_js()
    else "Listo (instalá Deno para evitar formatos omitidos en YouTube)"
)
estado_label = tk.Label(
    contenedor,
    text=texto_inicial,
    fg=MUTED,
    bg=BG_COLOR,
    font=("Segoe UI", 9),
)
estado_label.pack(anchor="w", pady=(0, 14))

# ==========================================
# PANEL DE LISTA DE DESCARGAS
# ==========================================
cabecera_lista = tk.Frame(contenedor, bg=BG_COLOR)
cabecera_lista.pack(fill="x", pady=(0, 6))

tk.Label(
    cabecera_lista,
    text="DESCARGAS",
    fg=VIOLET_SOFT,
    bg=BG_COLOR,
    font=("Segoe UI", 8, "bold"),
).pack(side="left")

contador_lista_label = tk.Label(
    cabecera_lista,
    text="0 temas",
    fg=MUTED,
    bg=BG_COLOR,
    font=("Segoe UI", 8),
)
contador_lista_label.pack(side="left", padx=(8, 0))

limpiar_btn = tk.Button(
    cabecera_lista,
    text="LIMPIAR",
    command=limpiar_lista,
    bg=BG_COLOR,
    fg=MUTED,
    activebackground=BG_COLOR,
    activeforeground=VIOLET_SOFT,
    font=("Segoe UI", 8, "bold"),
    relief="flat",
    bd=0,
    cursor="hand2",
)
limpiar_btn.pack(side="right")

marco_lista = tk.Frame(
    contenedor,
    bg=CARD_BG,
    highlightthickness=1,
    highlightbackground=BORDER_SUBTLE,
)
marco_lista.pack(fill="both", expand=True)

scroll_lista = ttk.Scrollbar(
    marco_lista,
    orient="vertical",
    style="Violet.Vertical.TScrollbar",
)
scroll_lista.pack(side="right", fill="y")

lista_descargas = ttk.Treeview(
    marco_lista,
    columns=("estado", "tema"),
    show="headings",
    style="Downloads.Treeview",
    selectmode="browse",
    yscrollcommand=scroll_lista.set,
)
lista_descargas.heading("estado", text="ESTADO", anchor="w")
lista_descargas.heading("tema", text="TEMA  (doble clic para ubicar el archivo)", anchor="w")
lista_descargas.column("estado", width=95, minwidth=85, stretch=False, anchor="w")
lista_descargas.column("tema", width=440, stretch=True, anchor="w")
lista_descargas.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=2)

scroll_lista.config(command=lista_descargas.yview)

# Colores por estado en la lista
lista_descargas.tag_configure("bajando", foreground=VIOLET_SOFT)
lista_descargas.tag_configure("convirtiendo", foreground=WHITE)
lista_descargas.tag_configure("listo", foreground=SUCCESS)
lista_descargas.tag_configure("error", foreground=ERROR_TEXT)

lista_descargas.bind("<Double-1>", abrir_tema_seleccionado)

app.mainloop()