"""Clipador: gera clipes verticais quando você fala "clipa", durante a live ou a partir de gravações.

Uso:  python clipador.py      (abre http://127.0.0.1:8765 no navegador)
"""
import hashlib
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import sysconfig
import threading
import time
import traceback
import unicodedata
import urllib.parse
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path, PurePosixPath

import av
import imageio_ffmpeg
import requests

RAIZ = Path(__file__).resolve().parent
DADOS, CLIPES, APROVADOS = RAIZ / "dados", RAIZ / "clipes", RAIZ / "aprovados"
PORTA = 8765
REPOSITORIO = "Marte08/Clipador"
REINICIAR = 42                   # código de saída que faz o iniciar.bat abrir o programa de novo
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
BAIXA_PRIORIDADE = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
EXTENSOES = {".mp4", ".mkv", ".mov", ".flv", ".ts"}
GRAPH = "https://graph.facebook.com/v26.0"
TIKTOK = "https://open.tiktokapis.com/v2"
REDIRECT = f"http://127.0.0.1:{PORTA}/tiktok/callback"

CONFIG_PADRAO = {
    "canal": "",                 # canal da Kick acompanhado ao vivo; vazio desliga
    "pasta_videos": str(RAIZ / "gravacoes"),
    "automatico": True,          # processa sozinho cada gravação nova
    "gatilhos": ["clipa", "klipa", "clipar"],
    "segundos_antes": 40,        # quanto do momento entra no clipe
    "margem_gatilho": 0.3,       # termina este tempo antes de você falar "clipa"
    "intervalo_minimo": 15,      # ignora um "clipa" repetido logo em seguida
    "webcam": [0, 0, 0.23, 0.235],  # [x, y, largura, altura], frações de 0 a 1
    "posicao_jogo": 0.5,         # 0 = esquerda, 0.5 = centro, 1 = direita
    "faixa_microfone": 0,        # faixa de áudio em que a sua voz é ouvida
    "legendas": True,
    "hashtags": "#kick #clipes #gameplay",
    "modelo": "auto",            # auto, small, medium, large-v3-turbo, large-v3
    "gpu": "auto",               # auto usa a placa NVIDIA se ela funcionar; False força o processador
    "idioma": "pt",
}
CREDENCIAIS_PADRAO = {
    "instagram": {"id_da_conta": "", "token": ""},
    "tiktok": {"client_key": "", "client_secret": ""},
}

SESSAO = secrets.token_hex(4)      # muda a cada abertura: a página percebe e se recarrega
trava = threading.RLock()
fila = queue.Queue()
trabalho = {"texto": "", "progresso": 0, "erro": ""}
aovivo = {"gravando": False, "texto": "", "erro": ""}
versao = {"instalada": "", "nova": "", "novidade": "", "conferida": "", "falha": "", "atualizando": False, "erro": ""}


# ---------------------------------------------------------------- arquivos

def ler(caminho, padrao):
    with trava:      # no Windows, ler enquanto outra parte grava faz a gravação falhar
        if not caminho.exists():
            return json.loads(json.dumps(padrao))
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    return {**padrao, **dados}


def gravar(caminho, dados):
    with trava:
        tmp = caminho.with_suffix(".tmp")
        tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, caminho)


def config():
    return ler(RAIZ / "config.json", CONFIG_PADRAO)


def credenciais():
    return ler(RAIZ / "credenciais.json", CREDENCIAIS_PADRAO)


def estado():
    return ler(DADOS / "estado.json", {"videos": {}, "clipes": {}, "pastas": []})


def mudar(tipo, chave, **campos):
    """Atualiza um vídeo ou clipe no estado salvo."""
    with trava:
        e = estado()
        e[tipo].setdefault(chave, {}).update(campos)
        gravar(DADOS / "estado.json", e)


def listar_videos():
    pasta = Path(config()["pasta_videos"])
    if not pasta.is_dir():
        return {}
    arquivos = [p for p in pasta.iterdir() if p.suffix.lower() in EXTENSOES]
    return {p.name: p for p in sorted(arquivos, key=lambda p: -p.stat().st_mtime)}


def duracao(video):
    with av.open(str(video)) as c:
        if not c.duration:
            raise RuntimeError("Não consegui ler a duração do vídeo. Converta para MP4 e tente de novo.")
        return c.duration / 1_000_000


def rodar_ffmpeg(args, pasta=None):
    r = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args],
                       cwd=pasta, stdin=subprocess.DEVNULL, capture_output=True, creationflags=BAIXA_PRIORIDADE)
    if r.returncode:
        raise RuntimeError("ffmpeg: " + r.stderr.decode("utf-8", "replace")[-600:])
    return r.stdout


# ---------------------------------------------------------------- fala

def normalizar(texto):
    sem_acento = unicodedata.normalize("NFD", texto.lower())
    return re.sub(r"[^a-z0-9 ]", "", "".join(c for c in sem_acento if unicodedata.category(c) != "Mn")).strip()


_modelo = None
_trava_modelo = threading.Lock()


def carregar_modelo(cfg):
    """Carrega o reconhecimento uma vez. Testa a placa de vídeo e, se ela falhar, usa o processador."""
    global _modelo
    if _modelo:
        return _modelo
    import numpy as np
    for pasta in (Path(sysconfig.get_paths()["purelib"]) / "nvidia").glob("*/bin"):
        os.environ["PATH"] = f"{pasta}{os.pathsep}{os.environ['PATH']}"
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(pasta))
    from faster_whisper import WhisperModel
    nome = cfg["modelo"]
    if cfg["gpu"]:
        try:
            m = WhisperModel("large-v3-turbo" if nome == "auto" else nome, device="cuda", compute_type="float16")
            list(m.transcribe(np.zeros(16000, np.float32), language="pt")[0])
            print("Reconhecimento de voz: placa de vídeo")
            _modelo = m
            return m
        except Exception as e:
            print(f"Reconhecimento de voz: processador (a placa de vídeo não pôde ser usada: {e})")
    _modelo = WhisperModel("small" if nome == "auto" else nome, device="cpu", compute_type="int8")
    return _modelo


def ouvir(video, inicio, fim, cfg, folga=4):
    """Palavras ditas entre inicio e fim. A folga evita cortar uma palavra na emenda."""
    import numpy as np
    base = max(0, inicio - folga)
    bruto = rodar_ffmpeg(["-ss", f"{base:.2f}", "-t", f"{fim + folga - base:.2f}", "-i", str(video),
                          "-map", f"0:a:{cfg['faixa_microfone']}", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"])
    audio = np.frombuffer(bruto, np.int16).astype(np.float32) / 32768
    if len(audio) < 1600:
        return []
    palavras = []
    with _trava_modelo:
        segmentos, _ = carregar_modelo(cfg).transcribe(
            audio, language=cfg["idioma"], word_timestamps=True, vad_filter=True,
            condition_on_previous_text=False, hotwords=" ".join(cfg["gatilhos"]))
        for s in segmentos:
            for p in s.words or []:
                a, b = base + float(p.start), base + float(p.end)
                if inicio <= (a + b) / 2 < fim:
                    palavras.append([round(a, 2), round(b, 2), p.word.strip()])
    return palavras


def transcrever(video, total, cfg):
    """Gravação completa, em blocos de 5 min para poupar memória e deixar a live passar na frente."""
    trabalho["texto"] = "Carregando o reconhecimento de voz (na primeira vez ele é baixado)"
    palavras, inicio = [], 0
    while inicio < total:
        palavras += ouvir(video, inicio, inicio + 300, cfg)
        inicio += 300
        trabalho.update(texto=f"Ouvindo {video.name}", progresso=min(1, inicio / total))
    return palavras


def achar_gatilhos(palavras, gatilhos, intervalo):
    """Momentos (em segundos) em que uma das frases-gatilho foi dita."""
    fala = [(a, normalizar(t)) for a, _, t in palavras]
    fala = [(a, t) for a, t in fala if t]
    frases = [normalizar(g).split() for g in gatilhos if normalizar(g)]
    achados = []
    for i, (a, _) in enumerate(fala):
        if any([t for _, t in fala[i:i + len(f)]] == f for f in frases):
            if not achados or a - achados[-1] >= intervalo:
                achados.append(a)
    return achados


# ---------------------------------------------------------------- vídeo

def tempo_ass(s):
    cs = max(0, round(s * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def criar_legenda(palavras, inicio, fim, destino):
    """Legenda de até 3 palavras, com a palavra falada em destaque."""
    fala = [(max(a, inicio) - inicio, min(b, fim) - inicio, re.sub(r"[{}\\]", "", t))
            for a, b, t in palavras if b > inicio and a < fim]
    grupos = []
    for p in fala:
        g = grupos[-1] if grupos else None
        if g and len(g) < 3 and p[0] - g[-1][1] < 0.6 and g[-1][2][-1:] not in ".?!":
            g.append(p)
        else:
            grupos.append([p])
    linhas = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, "
        "Outline, Shadow, Alignment, MarginL, MarginR, MarginV",
        "Style: P,Arial,84,&H00FFFFFF,&H00000000,&H00000000,-1,1,7,0,5,70,70,0", "",
        "[Events]", "Format: Layer, Start, End, Style, Text",
    ]
    for n, g in enumerate(grupos):
        for i, (a, b, _) in enumerate(g):
            limite = grupos[n + 1][0][0] if n + 1 < len(grupos) else fim - inicio
            ate = g[i + 1][0] if i + 1 < len(g) else min(b + 0.25, limite)
            if ate <= a:
                continue
            texto = " ".join("{\\c&H4DE1FF&}" + t.upper() + "{\\c&HFFFFFF&}" if j == i else t.upper()
                             for j, (_, _, t) in enumerate(g))
            linhas.append(f"Dialogue: 0,{tempo_ass(a)},{tempo_ass(ate)},P,{{\\pos(540,760)}}{texto}")
    destino.write_text("\n".join(linhas), encoding="utf-8")
    return bool(grupos)


_codificador = None


def codificador():
    """Usa o codificador da placa NVIDIA quando ele funciona; senão, o processador."""
    global _codificador
    if not _codificador:
        nvidia = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
        try:
            rodar_ffmpeg(["-f", "lavfi", "-i", "color=s=640x640:d=0.2", *nvidia, "-f", "null", "-"])
            _codificador = nvidia
        except RuntimeError:
            _codificador = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    return _codificador


def renderizar(video, inicio, fim, palavras, cfg, destino):
    x, y, w, h = cfg["webcam"]
    pos = min(1, max(0, float(cfg["posicao_jogo"])))
    cobrir = "scale={0}:{1}:force_original_aspect_ratio=increase,crop={0}:{1}"
    filtro = (
        f"[0:v]split[a][b];"
        f"[a]crop=iw*{w:.5f}:ih*{h:.5f}:iw*{x:.5f}:ih*{y:.5f},{cobrir.format(1080, 640)},setsar=1[cam];"
        f"[b]{cobrir.format(1080, 1280)}:(iw-1080)*{pos:.4f}:0,setsar=1[jogo];"
        f"[cam][jogo]vstack,format=yuv420p"
    )
    nome_ass = destino.stem + ".ass"
    ass = destino.parent / nome_ass
    if cfg["legendas"] and criar_legenda(palavras, inicio, fim, ass):
        filtro += f",ass={nome_ass}"
    tmp = destino.with_name(destino.stem + ".parcial.mp4")
    try:
        rodar_ffmpeg(["-ss", f"{inicio:.2f}", "-t", f"{fim - inicio:.2f}", "-i", str(video.resolve()),
                      "-filter_complex", filtro + "[v]", "-map", "[v]", "-map", "0:a:0?",
                      "-fpsmax", "60", *codificador(), "-maxrate", "12M",
                      "-bufsize", "24M", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                      "-movflags", "+faststart", str(tmp)], pasta=destino.parent)
        os.replace(tmp, destino)
    finally:
        ass.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)


def arquivo_transcricao(video):
    fixo = estado()["videos"].get(video.name, {}).get("fala")     # gravada ao vivo: o arquivo mudava de tamanho
    if fixo:
        return DADOS / fixo
    s = video.stat()
    chave = hashlib.sha1(f"{video.name}|{s.st_size}|{int(s.st_mtime)}".encode()).hexdigest()[:16]
    return DADOS / f"fala_{chave}.json"


def criar_clipe(video, t, palavras, cfg, total):
    fim = max(1, t - cfg["margem_gatilho"])
    inicio = max(0, fim - cfg["segundos_antes"])
    chave = secrets.token_hex(6)
    renderizar(video, inicio, fim, palavras, cfg, CLIPES / f"{chave}.mp4")
    mudar("clipes", chave, video=video.name, gatilho=t, inicio=round(inicio, 1), fim=round(fim, 1), total=total,
          situacao="revisar", legenda=cfg["hashtags"], versao=1, envios={}, criado=time.time())


def processar(nome):
    cfg = config()
    video = listar_videos()[nome]
    total = duracao(video)
    cache = arquivo_transcricao(video)
    if cache.exists():
        palavras = json.loads(cache.read_text(encoding="utf-8"))
    else:
        palavras = transcrever(video, total, cfg)
        gravar(cache, palavras)
    momentos = achar_gatilhos(palavras, cfg["gatilhos"], cfg["intervalo_minimo"])
    feitos = [c["gatilho"] for c in estado()["clipes"].values() if c["video"] == nome]
    for n, t in enumerate(momentos):
        trabalho.update(texto=f"Montando o clipe {n + 1} de {len(momentos)}", progresso=n / len(momentos))
        if any(abs(t - f) < 1 for f in feitos):
            continue
        criar_clipe(video, t, palavras, cfg, total)
    mudar("videos", nome, situacao="pronto", encontrados=len(momentos))


def ajustar(chave, inicio, fim):
    c = estado()["clipes"][chave]
    video = listar_videos().get(c["video"])
    if not video:
        raise RuntimeError("A gravação original não está mais na pasta, então não dá para refazer o corte.")
    trabalho.update(texto="Refazendo o corte", progresso=0.3)
    palavras = json.loads(arquivo_transcricao(video).read_text(encoding="utf-8"))
    renderizar(video, inicio, fim, palavras, config(), CLIPES / f"{chave}.mp4")
    mudar("clipes", chave, inicio=inicio, fim=fim, versao=c["versao"] + 1, situacao="revisar")


# ---------------------------------------------------------------- Kick e ao vivo

def abrir_gravacao(sessao, url):
    """Acha o vídeo de uma live antiga. Consulta o canal da mesma forma que a busca da live, que é mais
    estável do que procurar o número do canal dentro da página do vídeo."""
    from streamlink.plugin.api import validate
    from streamlink.stream.hls import HLSStream
    _, classe, endereco = sessao.resolve_url(url)
    kick = classe(sessao, endereco)
    canal, video = kick.match["channel"], kick.match["vod"]

    def numero_do_canal(d):
        return isinstance(d, dict) and d.get("id")

    def endereco_do_video(d):
        d = d.get("data", d) if isinstance(d, dict) else {}
        return isinstance(d, dict) and (d.get("recording_url") or d.get("source"))

    numero = kick._query_api(f"https://kick.com/api/v2/channels/{canal}",
                             validate.Schema(validate.transform(numero_do_canal)))
    print(f"Kick: canal {canal} encontrado, número {numero}")
    m3u8 = kick._query_api(kick._URL_API_VOD.format(channel=numero, vod=video),
                           validate.Schema(validate.transform(endereco_do_video)))
    print("Kick: vídeo encontrado")
    variantes = HLSStream.parse_variant_playlist(sessao, m3u8)
    if not variantes:
        return HLSStream(sessao, m3u8)
    from streamlink.plugin.plugin import stream_weight
    return variantes[max(variantes, key=lambda q: stream_weight(q)[0])]


def abrir_kick(url):
    """Vídeo da Kick em melhor qualidade, ou None se o canal está offline."""
    from streamlink import Streamlink
    from streamlink.exceptions import StreamlinkError
    sessao = Streamlink()
    # Se a Kick pedir a verificação "você é humano", o programa avisa e para: não tenta passar por ela.
    sessao.set_option("webbrowser", False)
    sessao.set_option("stream-segment-threads", 4)
    try:
        if "/videos/" in url:
            return abrir_gravacao(sessao, url)
        return sessao.streams(url).get("best")
    except StreamlinkError as e:
        if "403" in str(e):
            raise RuntimeError("A Kick bloqueou o acesso automático.")
        raise RuntimeError(f"Não consegui acessar a Kick: {str(e)[:160]}")


def baixar(fluxo, destino, avanco=lambda mb: None):
    """Salva o vídeo da Kick em .ts, que pode ser lido enquanto ainda está sendo gravado."""
    entrada = fluxo.open()
    ff = subprocess.Popen([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", "pipe:0", "-map", "0:v:0",
                           "-map", "0:a:0", "-c", "copy", "-f", "mpegts", "-flush_packets", "1", str(destino)],
                          stdin=subprocess.PIPE, creationflags=BAIXA_PRIORIDADE)
    total = 0
    try:
        while dados := entrada.read(1 << 16):
            ff.stdin.write(dados)
            total += len(dados)
            avanco(total / 1e6)
    finally:
        entrada.close()
        try:
            ff.stdin.close()
        except OSError:
            pass
        ff.wait(timeout=60)


def baixar_gravacao(link):
    nome = f"kick_{link.rsplit('/', 1)[1][:8]}.ts"
    mudar("videos", nome, situacao="baixando", mb=0)
    destino = Path(config()["pasta_videos"]) / nome
    ultimo = [0.0]

    def avanco(mb):
        if time.time() - ultimo[0] > 3:
            ultimo[0] = time.time()
            mudar("videos", nome, mb=round(mb))
    try:
        fluxo = abrir_kick(link)
        if not fluxo:
            raise RuntimeError("Não encontrei esse vídeo na Kick.")
        baixar(fluxo, destino, avanco)
        enfileirar_video(nome)
    except Exception as e:
        traceback.print_exc()
        mudar("videos", nome, situacao="erro")
        trabalho["erro"] = f"{e} Baixe o vídeo pelo site da Kick e coloque o arquivo na pasta das gravações."


def acompanhar(video, terminou):
    """Ouve um arquivo que ainda está sendo gravado e cria os clipes na hora."""
    nome = video.name
    fala = f"fala_{secrets.token_hex(8)}.json"
    mudar("videos", nome, situacao="aovivo", fala=fala)
    aovivo.update(gravando=True, erro="", texto="Live encontrada. Preparando o reconhecimento de voz.")
    palavras, feitos, pos = [], [], 0.0
    gravar(DADOS / fala, palavras)
    try:
        while True:
            fim = terminou()
            try:
                total = duracao(video)
            except Exception:         # o arquivo acabou de ser criado
                total = 0
            atraso = total - pos - (0 if fim else 4)
            if atraso >= 12 or (fim and atraso > 0):
                cfg = config()
                ate = min(total, pos + 120) if fim or atraso > 120 else pos + 12
                palavras += ouvir(video, pos, ate, cfg)
                pos = ate
                gravar(DADOS / fala, palavras)
                for t in achar_gatilhos(palavras, cfg["gatilhos"], cfg["intervalo_minimo"]):
                    if all(abs(t - f) >= 1 for f in feitos):
                        feitos.append(t)
                        aovivo["texto"] = "Ouvi! Montando o clipe."
                        try:
                            criar_clipe(video, t, palavras, cfg, total)
                        except Exception as e:
                            traceback.print_exc()
                            aovivo["erro"] = f"Um clipe falhou: {e}"
                aovivo["texto"] = f"Ouvindo a live. {len(feitos)} clipe(s) até agora."
            elif fim:
                break
            else:
                time.sleep(1)
    finally:
        mudar("videos", nome, situacao="pronto", encontrados=len(feitos))
        aovivo.update(gravando=False, texto="")


def gravacao_em_andamento():
    """Um .ts do OBS que está crescendo agora."""
    e = estado()["videos"]
    for n, p in listar_videos().items():
        if p.suffix.lower() == ".ts" and time.time() - p.stat().st_mtime < 15 \
                and e.get(n, {}).get("situacao") in (None, "antigo"):
            return p


def vigiar_live():
    proxima = 0
    while True:
        try:
            cfg = config()
            if versao["atualizando"]:
                time.sleep(2)
                continue
            if cfg["automatico"] and (p := gravacao_em_andamento()):
                acompanhar(p, lambda: time.time() - p.stat().st_mtime > 60)
            elif cfg["canal"] and time.time() >= proxima:
                proxima = time.time() + 45
                fluxo = abrir_kick(f"https://kick.com/{cfg['canal']}")
                aovivo.update(erro="", texto=f"Esperando a live de {cfg['canal']} começar.")
                if fluxo:
                    acompanhar_kick(fluxo, cfg)
            elif not cfg["canal"]:
                aovivo.update(erro="", texto="")
        except Exception as e:
            traceback.print_exc()
            proxima = time.time() + 120
            aovivo.update(texto="", erro=f"{e} Para clipes ao vivo sem depender da Kick, grave no OBS em "
                                        "formato MPEG-TS (.ts) durante a live. O LEIA-ME mostra como.")
        time.sleep(5)


def acompanhar_kick(fluxo, cfg):
    comeco = time.time()
    video = Path(cfg["pasta_videos"]) / time.strftime("aovivo_%Y-%m-%d_%Hh%Mm%S.ts")
    mudar("videos", video.name, situacao="aovivo")
    t = threading.Thread(target=baixar, args=(fluxo, video), daemon=True)
    t.start()
    try:
        acompanhar(video, lambda: not t.is_alive())
    finally:      # a mesma live gravada também no OBS não vira clipe repetido
        conhecidos = estado()["videos"]
        for n, p in listar_videos().items():
            if n not in conhecidos and p.stat().st_mtime > comeco:
                mudar("videos", n, situacao="antigo")


# ---------------------------------------------------------------- postagem

def resposta(r, servico):
    try:
        d = r.json()
    except ValueError:
        raise RuntimeError(f"{servico} respondeu com erro {r.status_code}")
    erro = d.get("error")
    if isinstance(erro, dict) and erro.get("code") not in (None, "ok"):
        raise RuntimeError(f"{servico}: {erro.get('message') or erro['code']}")
    if isinstance(erro, str) and erro:
        raise RuntimeError(f"{servico}: {d.get('error_description') or erro}")
    if not r.ok:
        raise RuntimeError(f"{servico} respondeu com erro {r.status_code}: {str(d)[:200]}")
    return d


def postar_instagram(arquivo, legenda):
    c = credenciais()["instagram"]
    auth = {"Authorization": f"Bearer {c['token']}"}
    d = resposta(requests.post(f"{GRAPH}/{c['id_da_conta']}/media", headers=auth, timeout=60, data={
        "media_type": "REELS", "upload_type": "resumable", "caption": legenda}), "Instagram")
    with arquivo.open("rb") as f:
        resposta(requests.post(f"https://rupload.facebook.com/ig-api-upload/v26.0/{d['id']}", data=f, timeout=900,
                               headers={"Authorization": f"OAuth {c['token']}", "offset": "0",
                                        "file_size": str(arquivo.stat().st_size)}), "Instagram")
    for _ in range(40):
        s = resposta(requests.get(f"{GRAPH}/{d['id']}", headers=auth, timeout=60,
                                  params={"fields": "status_code,status"}), "Instagram")
        if s["status_code"] == "FINISHED":
            break
        if s["status_code"] in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram recusou o vídeo: {s.get('status', '')}")
        time.sleep(15)
    else:
        raise RuntimeError("O Instagram demorou demais para processar o vídeo. Tente de novo mais tarde.")
    resposta(requests.post(f"{GRAPH}/{c['id_da_conta']}/media_publish", headers=auth, timeout=120,
                           data={"creation_id": d["id"]}), "Instagram")
    return "Publicado no Instagram"


def salvar_token_tiktok(campos):
    c = credenciais()["tiktok"]
    d = resposta(requests.post(f"{TIKTOK}/oauth/token/", timeout=60, data={
        "client_key": c["client_key"], "client_secret": c["client_secret"], **campos}), "TikTok")
    gravar(DADOS / "tiktok_token.json", {"acesso": d["access_token"], "renovacao": d["refresh_token"],
                                         "vence": time.time() + d["expires_in"] - 300})
    return d["access_token"]


def postar_tiktok(arquivo, _legenda):
    """Envia como rascunho; você finaliza a postagem no aplicativo do TikTok."""
    t = json.loads((DADOS / "tiktok_token.json").read_text(encoding="utf-8"))
    acesso = t["acesso"] if time.time() < t["vence"] else \
        salvar_token_tiktok({"grant_type": "refresh_token", "refresh_token": t["renovacao"]})
    auth = {"Authorization": f"Bearer {acesso}"}
    tamanho = arquivo.stat().st_size
    parte = tamanho if tamanho <= 64_000_000 else 10_000_000
    partes = tamanho // parte
    d = resposta(requests.post(f"{TIKTOK}/post/publish/inbox/video/init/", headers=auth, timeout=60, json={
        "source_info": {"source": "FILE_UPLOAD", "video_size": tamanho, "chunk_size": parte,
                        "total_chunk_count": partes}}), "TikTok")["data"]
    with arquivo.open("rb") as f:
        for i in range(partes):
            dados = f.read() if i == partes - 1 else f.read(parte)
            r = requests.put(d["upload_url"], data=dados, timeout=900, headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {i * parte}-{i * parte + len(dados) - 1}/{tamanho}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"TikTok não aceitou o envio (erro {r.status_code})")
    for _ in range(24):
        s = resposta(requests.post(f"{TIKTOK}/post/publish/status/fetch/", headers=auth, timeout=60,
                                   json={"publish_id": d["publish_id"]}), "TikTok")["data"]
        if s["status"] in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
            return "Rascunho no TikTok: abra a notificação no app para postar"
        if s["status"] == "FAILED":
            raise RuntimeError(f"TikTok recusou o vídeo: {s.get('fail_reason', '')}")
        time.sleep(5)
    return "Enviado ao TikTok, ainda em processamento: confira as notificações do app"


def plataformas():
    c = credenciais()
    return {"instagram": bool(c["instagram"]["token"] and c["instagram"]["id_da_conta"]),
            "tiktok": (DADOS / "tiktok_token.json").exists(),
            "tiktok_configurado": bool(c["tiktok"]["client_key"] and c["tiktok"]["client_secret"])}


def publicar(chave, destinos):
    c = estado()["clipes"][chave]
    arquivo = CLIPES / f"{chave}.mp4"
    base = f"{Path(c['video']).stem}_{int(c['gatilho'])}s"
    shutil.copy2(arquivo, APROVADOS / f"{base}.mp4")
    (APROVADOS / f"{base}.txt").write_text(c["legenda"], encoding="utf-8")
    envios = dict(c["envios"])
    for d in destinos:
        if envios.get(d, {}).get("ok"):      # nunca posta o mesmo clipe duas vezes
            continue
        trabalho.update(texto=f"Enviando para o {d.capitalize()}", progresso=0.5)
        try:
            msg = {"instagram": postar_instagram, "tiktok": postar_tiktok}[d](arquivo, c["legenda"])
            envios[d] = {"ok": True, "msg": msg}
        except Exception as e:
            envios[d] = {"ok": False, "msg": str(e)}
        mudar("clipes", chave, envios=envios)
    falhou = any(not envios.get(d, {}).get("ok") for d in destinos)
    mudar("clipes", chave, situacao="revisar" if falhou else "aprovado")


# ---------------------------------------------------------------- atualização pelo GitHub

PROTEGIDAS = {"dados", "gravacoes", "clipes", "aprovados", ".venv"}


def arquivos_do_pacote(pacote):
    """Só código entra. Os .bat ficam de fora: o Windows se perde se o arquivo muda enquanto roda."""
    for info in pacote.infolist():
        partes = PurePosixPath(info.filename).parts[1:]      # a primeira pasta é o nome do repositório
        if info.is_dir() or not partes or partes[0] in PROTEGIDAS:
            continue
        if any(p in ("..", "") or ":" in p or "\\" in p for p in partes):
            continue
        if PurePosixPath(partes[-1]).suffix in (".py", ".html", ".txt", ".md"):
            yield Path(*partes), pacote.read(info)


def ultima_versao():
    r = requests.get(f"https://api.github.com/repos/{REPOSITORIO}/commits/main", timeout=20)
    if r.ok:
        d = r.json()
        return d["sha"], d["commit"]["message"].splitlines()[0]
    # a consulta acima tem limite por hora; esta, a mesma que o Git usa, serve de reserva
    r = requests.get(f"https://github.com/{REPOSITORIO}.git/info/refs?service=git-upload-pack", timeout=20)
    r.raise_for_status()
    m = re.search(r"([0-9a-f]{40}) refs/heads/main", r.text)
    if not m:
        raise RuntimeError("o GitHub não informou a versão")
    return m[1], "melhorias e correções"


def procurar_versao():
    instalada = ler(DADOS / "versao.json", {"codigo": ""})["codigo"]
    versao["instalada"] = instalada[:7]
    try:
        sha, texto = ultima_versao()
    except Exception as e:
        print(f"Não consegui consultar a versão no GitHub: {e}")
        versao["falha"] = str(e)[:200]
        return
    novo = sha != instalada
    versao.update(nova=sha if novo else "", novidade=texto if novo else "", falha="",
                  conferida=time.strftime("%H:%M"))


def ocupado():
    return aovivo["gravando"] or trabalho["texto"] or not fila.empty() or any(
        v["situacao"] in ("baixando", "fila") for v in estado()["videos"].values())


def atualizar():
    """Baixa a versão nova, confere se ela abre e só então troca os arquivos."""
    try:
        sha = versao["nova"]
        r = requests.get(f"https://codeload.github.com/{REPOSITORIO}/zip/{sha}", timeout=120)
        r.raise_for_status()
        with zipfile.ZipFile(BytesIO(r.content)) as pacote:
            novos = dict(arquivos_do_pacote(pacote))
        if Path("clipador.py") not in novos or Path("pagina.html") not in novos:
            raise RuntimeError("A versão do GitHub está incompleta.")
        teste = DADOS / "versao_nova"
        shutil.rmtree(teste, ignore_errors=True)
        for nome, conteudo in novos.items():
            (teste / nome).parent.mkdir(parents=True, exist_ok=True)
            (teste / nome).write_bytes(conteudo)
        req = Path("requirements.txt")
        if req in novos and (not (RAIZ / req).exists() or
                             novos[req].split() != (RAIZ / req).read_bytes().split()):
            subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(teste / req)], check=True)
        t = subprocess.run([sys.executable, str(teste / "clipador.py"), "--verificar"], capture_output=True,
                           timeout=120)
        if t.returncode:
            raise RuntimeError("A versão nova não abriu. Nada foi trocado. " +
                               t.stderr.decode("utf-8", "replace")[-200:])
        if ocupado():
            raise RuntimeError("Uma live ou um clipe começou agora. Atualize quando terminar.")
        for nome, conteudo in novos.items():
            alvo = RAIZ / nome
            if alvo.exists():
                copia = DADOS / "versao_anterior" / nome
                copia.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(alvo, copia)
            alvo.parent.mkdir(parents=True, exist_ok=True)
            tmp = alvo.with_name(alvo.name + ".tmp")
            tmp.write_bytes(conteudo)
            os.replace(tmp, alvo)
        gravar(DADOS / "versao.json", {"codigo": sha})
        shutil.rmtree(teste, ignore_errors=True)
        print("Atualizado. Reiniciando.", flush=True)
        os._exit(REINICIAR)
    except Exception as e:
        traceback.print_exc()
        versao.update(atualizando=False, erro=f"Não consegui atualizar: {e}")


def vigiar_versao():
    while True:
        try:
            procurar_versao()
        except Exception:
            pass      # sem internet: tenta de novo depois
        time.sleep(300)


# ---------------------------------------------------------------- tarefas em segundo plano

def trabalhador():
    while True:
        tipo, chave, args = fila.get()
        trabalho.update(texto="Começando", progresso=0, erro="")
        try:
            {"processar": processar, "ajustar": ajustar, "publicar": publicar}[tipo](chave, *args)
        except Exception as e:
            traceback.print_exc()
            trabalho["erro"] = str(e)
            if tipo == "processar":
                mudar("videos", chave, situacao="erro")
            else:
                mudar("clipes", chave, situacao="revisar")
        trabalho.update(texto="", progresso=0)


def enfileirar_video(nome):
    with trava:
        if estado()["videos"].get(nome, {}).get("situacao") in ("fila", "aovivo"):
            return
        mudar("videos", nome, situacao="fila")
    fila.put(("processar", nome, ()))


def vigiar_pasta():
    """Processa gravações novas. As que já existiam ao conhecer a pasta esperam o seu clique."""
    while True:
        try:
            cfg = config()
            videos = listar_videos()
            with trava:
                e = estado()
                if cfg["pasta_videos"] not in e["pastas"]:
                    e["pastas"].append(cfg["pasta_videos"])
                    for n in videos:
                        e["videos"].setdefault(n, {"situacao": "antigo"})
                    gravar(DADOS / "estado.json", e)
            if cfg["automatico"] and not aovivo["gravando"]:
                for n, p in videos.items():
                    parado = time.time() - p.stat().st_mtime > 120   # a gravação já terminou
                    if n not in e["videos"] and parado:
                        enfileirar_video(n)
        except Exception:
            traceback.print_exc()
        time.sleep(20)


# ---------------------------------------------------------------- página local

class Pagina(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    pkce = {}

    def log_message(self, *_):
        pass

    def enviar(self, corpo, tipo="application/json", codigo=200, extra=None):
        if not isinstance(corpo, bytes):
            corpo = (corpo if isinstance(corpo, str) else json.dumps(corpo)).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo + ("; charset=utf-8" if "text" in tipo else ""))
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corpo)

    def local(self):
        """Só aceita pedidos vindos desta própria página, não de outros sites abertos no navegador."""
        hosts = {f"127.0.0.1:{PORTA}", f"localhost:{PORTA}"}
        origem = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (not origem or origem.removeprefix("http://") in hosts)

    def do_GET(self):
        if not self.local():
            return self.enviar({"erro": "Acesso negado"}, codigo=403)
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if u.path == "/":
                self.enviar((RAIZ / "pagina.html").read_bytes(), "text/html")
            elif u.path == "/api/estado":
                e = estado()
                videos = [{"nome": n, **e["videos"].get(n, {"situacao": "novo"})} for n in listar_videos()]
                clipes = sorted(({"id": k, **c} for k, c in e["clipes"].items()),
                                key=lambda c: -c["criado"])
                self.enviar({"config": config(), "videos": videos, "clipes": clipes, "trabalho": trabalho, "aovivo": aovivo,
                             "versao": versao, "ocupado": bool(ocupado()), "sessao": SESSAO,
                             "plataformas": plataformas()})
            elif u.path == "/quadro":
                video = listar_videos()[q["video"]]
                t = duracao(video) * min(0.99, max(0, float(q.get("pos", 0.5))))
                self.enviar(rodar_ffmpeg(["-ss", str(t), "-i", str(video), "-frames:v", "1", "-vf", "scale=1280:-2",
                                          "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"]), "image/jpeg")
            elif m := re.fullmatch(r"/clipe/([0-9a-f]{12})\.mp4", u.path):
                self.enviar_video(CLIPES / f"{m[1]}.mp4")
            elif m := re.fullmatch(r"/capa/([0-9a-f]{12})\.jpg", u.path):
                self.enviar(rodar_ffmpeg(["-ss", "1", "-i", str(CLIPES / f"{m[1]}.mp4"), "-frames:v", "1",
                                          "-vf", "scale=540:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5",
                                          "-"]), "image/jpeg")
            elif u.path == "/tiktok/login":
                verif, est = secrets.token_hex(32), secrets.token_hex(16)
                Pagina.pkce = {"verificador": verif, "estado": est}
                self.enviar("", codigo=302, extra={"Location": "https://www.tiktok.com/v2/auth/authorize/?" +
                            urllib.parse.urlencode({
                                "client_key": credenciais()["tiktok"]["client_key"], "response_type": "code",
                                "scope": "user.info.basic,video.upload", "redirect_uri": REDIRECT, "state": est,
                                "code_challenge": hashlib.sha256(verif.encode()).hexdigest(),
                                "code_challenge_method": "S256"})})
            elif u.path == "/tiktok/callback":
                esperado = Pagina.pkce.get("estado")
                if not esperado or q.get("state") != esperado or "code" not in q:
                    raise RuntimeError("O login do TikTok não foi concluído. " + q.get("error_description", ""))
                salvar_token_tiktok({"grant_type": "authorization_code", "code": q["code"], "redirect_uri": REDIRECT,
                                     "code_verifier": Pagina.pkce["verificador"]})
                Pagina.pkce = {}
                self.enviar("", codigo=302, extra={"Location": "/"})
            else:
                self.enviar({"erro": "Não encontrado"}, codigo=404)
        except (BrokenPipeError, ConnectionError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.enviar({"erro": str(e)}, codigo=500)

    def enviar_video(self, arquivo):
        tamanho = arquivo.stat().st_size
        m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        a = int(m[1]) if m else 0
        b = min(int(m[2]) if m and m[2] else tamanho - 1, tamanho - 1)
        if a > b:
            return self.enviar("", codigo=416, extra={"Content-Range": f"bytes */{tamanho}"})
        self.send_response(206 if m else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(b - a + 1))
        if m:
            self.send_header("Content-Range", f"bytes {a}-{b}/{tamanho}")
        self.end_headers()
        with arquivo.open("rb") as f:      # fecha logo: no Windows um arquivo aberto não pode ser trocado
            f.seek(a)
            falta = b - a + 1
            while falta > 0 and (dados := f.read(min(falta, 1 << 18))):
                self.wfile.write(dados)
                falta -= len(dados)

    def do_POST(self):
        if not self.local() or self.headers.get("Content-Type") != "application/json":
            self.close_connection = True
            return self.enviar({"erro": "Acesso negado"}, codigo=403)
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.acao(self.path, d)
            self.enviar({"ok": True})
        except Exception as e:
            self.enviar({"erro": str(e)}, codigo=400)

    def acao(self, rota, d):
        if rota == "/api/config":
            novo = {k: v for k, v in d.items() if k in CONFIG_PADRAO}
            if "pasta_videos" in novo and not Path(novo["pasta_videos"]).is_dir():
                raise ValueError("Essa pasta não existe. Copie o caminho completo dela.")
            if "canal" in novo:
                novo["canal"] = novo["canal"].strip().rstrip("/").rsplit("/", 1)[-1].lstrip("@").lower()
                if not re.fullmatch(r"[a-z0-9_-]*", novo["canal"]):
                    raise ValueError("Escreva só o nome do canal, como aparece no endereço kick.com/nome.")
            if novo.get("webcam") and (len(novo["webcam"]) != 4 or min(novo["webcam"][2:]) < 0.02):
                raise ValueError("Marque uma área maior para a webcam.")
            with trava:
                gravar(RAIZ / "config.json", {**config(), **novo})
            return
        if rota == "/api/procurar_versao":
            return procurar_versao()
        if rota == "/api/atualizar":
            with trava:
                if versao["atualizando"] or not versao["nova"]:
                    return
                if ocupado():
                    raise ValueError("Espere a live ou o clipe em andamento terminar para atualizar.")
                versao.update(atualizando=True, erro="")
            threading.Thread(target=atualizar, daemon=True).start()
            return
        if versao["atualizando"]:
            raise ValueError("O Clipador está atualizando. Tente de novo em alguns segundos.")
        if rota == "/api/processar":
            if d["video"] not in listar_videos():
                raise ValueError("Vídeo não encontrado")
            return enfileirar_video(d["video"])
        if rota == "/api/baixar":
            m = re.match(r"https?://(?:www\.)?kick\.com/([\w-]+)/videos/([\w-]+)", d["link"].strip())
            if not m:
                raise ValueError("Cole o link de um vídeo, no formato kick.com/canal/videos/...")
            threading.Thread(target=baixar_gravacao, args=(f"https://kick.com/{m[1]}/videos/{m[2]}",),
                             daemon=True).start()
            return
        chave = d["id"]
        with trava:
            c = estado()["clipes"][chave]
            if rota == "/api/recuperar":
                if c["situacao"] == "descartado":
                    mudar("clipes", chave, situacao="revisar")
                return
            if c["situacao"] != "revisar":
                raise ValueError("Este clipe já está sendo processado ou já foi aprovado.")
            if rota == "/api/ajustar":
                a, b = float(d["inicio"]), float(d["fim"])
                video = listar_videos().get(c["video"])
                total = duracao(video) if video else c["total"]      # ao vivo, a gravação continua crescendo
                if not (0 <= a < b <= total + 1 and 3 <= b - a <= 180):
                    raise ValueError("O clipe precisa ter entre 3 e 180 segundos, dentro da gravação.")
                mudar("clipes", chave, situacao="ocupado", legenda=d["legenda"])
                fila.put(("ajustar", chave, (a, b)))
            elif rota == "/api/aprovar":
                prontas = plataformas()
                destinos = [x for x in d["destinos"] if x in ("instagram", "tiktok") and prontas[x]]
                mudar("clipes", chave, situacao="ocupado", legenda=d["legenda"])
                fila.put(("publicar", chave, (destinos,)))
            elif rota == "/api/descartar":
                mudar("clipes", chave, situacao="descartado")
            else:
                raise ValueError("Ação desconhecida")


def main():
    for p in (DADOS, CLIPES, APROVADOS, RAIZ / "gravacoes"):
        p.mkdir(exist_ok=True)
    for nome, padrao in (("config.json", CONFIG_PADRAO), ("credenciais.json", CREDENCIAIS_PADRAO)):
        if not (RAIZ / nome).exists():
            gravar(RAIZ / nome, padrao)
    salvo = json.loads((RAIZ / "config.json").read_text(encoding="utf-8"))
    if "canal" not in salvo:      # veio da primeira versão
        for k in ("modelo", "gpu"):
            salvo.pop(k, None)
        salvo["webcam"] = salvo.get("webcam") or CONFIG_PADRAO["webcam"]
        gravar(RAIZ / "config.json", {**CONFIG_PADRAO, **salvo})
    with trava:      # o que ficou pela metade quando o programa foi fechado volta a ficar disponível
        e = estado()
        for v in e["videos"].values():
            v["situacao"] = "antigo" if v["situacao"] in ("fila", "aovivo", "baixando") else v["situacao"]
        for c in e["clipes"].values():
            c["situacao"] = "revisar" if c["situacao"] == "ocupado" else c["situacao"]
        gravar(DADOS / "estado.json", e)
    servidor = ThreadingHTTPServer(("127.0.0.1", PORTA), Pagina)
    threading.Thread(target=trabalhador, daemon=True).start()
    threading.Thread(target=vigiar_pasta, daemon=True).start()
    threading.Thread(target=vigiar_live, daemon=True).start()
    threading.Thread(target=vigiar_versao, daemon=True).start()
    print(f"Clipador aberto em http://127.0.0.1:{PORTA}  (feche esta janela para encerrar)")
    if not os.environ.get("CLIPADOR_REINICIO"):
        webbrowser.open(f"http://127.0.0.1:{PORTA}")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    if "--verificar" in sys.argv:      # a atualização usa isto para testar a versão nova
        import faster_whisper  # noqa: F401
        import streamlink  # noqa: F401
        sys.exit(0)
    main()
