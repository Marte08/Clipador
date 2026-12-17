"""Clipador: gera clipes verticais quando você fala "clipa", durante a live ou a partir de gravações.

Uso:  python clipador.py      (abre http://127.0.0.1:8765 no navegador)
"""
import base64
import difflib
import hashlib
import importlib
import json
import mimetypes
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
DADOS, CLIPES, APROVADOS, MUSICAS, MONTAGENS = RAIZ / "dados", RAIZ / "clipes", RAIZ / "aprovados", RAIZ / "musicas", \
    RAIZ / "montagens"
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
    "gatilhos": ["clipa", "clipe", "clipar", "alguém clipa"],
    "formato": "vertical",       # vertical (TikTok e Reels), tela (gravação inteira) ou ambos
    "segundos_antes": 40,        # quanto do momento entra no clipe
    "margem_gatilho": 0.3,       # termina este tempo antes de você falar "clipa"
    "intervalo_minimo": 15,      # ignora um "clipa" repetido logo em seguida
    "webcam": [0, 0, 0.23, 0.235],  # [x, y, largura, altura], frações de 0 a 1
    "posicao_jogo": 0.5,         # 0 = esquerda, 0.5 = centro, 1 = direita
    "faixa_microfone": 0,        # faixa de áudio em que a sua voz é ouvida
    "legendas": True,
    "zoom": True,                # aproxima a imagem quando você reage
    "abertura": True,            # telinha do canal no começo do clipe
    "final": True,               # e no fim
    "abertura_seg": 2,
    "final_seg": 3,
    "telas_na_cheia": True,      # também nos clipes em tela cheia
    "texto_cima": "Clipe tirado das lives em",
    "texto_canal": "",           # vazio usa kick.com/ e o canal
    "texto_baixo": "Live todos os dias à noite",
    "hashtags": "#kick #clipes #gameplay",
    "highlights": {              # aba Highlights, separada dos clipes por voz
        "so_hs": True, "minimo": 1, "max_tiros": 0,      # 0 = sem limite
        "antes": 4, "depois": 1.5, "juntar": 12,         # segundos; juntar = kills próximas viram uma jogada
        "cortar": True, "zoom": True, "formato": "jogo", "auto": False,
        "hashtags": "#valorant #highlights #headshot"},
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
aovivo = {"gravando": False, "video": "", "texto": "", "erro": ""}
criando = set()                  # clipes pedidos na página que estão sendo montados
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


def gravacao(nome):
    """Uma gravação da pasta ou uma montagem de highlights, que não aparece entre as lives."""
    montada = MONTAGENS / Path(nome).name
    return listar_videos().get(nome) or (montada if montada.is_file() else None)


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


def ouvir(video, inicio, fim, cfg, folga=4, dica=False):
    """Palavras ditas entre inicio e fim. A folga evita cortar uma palavra na emenda.
    A dica diz ao reconhecimento quais são as palavras-gatilho. Ela só serve para conferir um trecho curto:
    usada na live toda, faz o modelo "ouvir" a palavra no barulho do jogo."""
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
            vad_parameters={"threshold": 0.3 if dica else 0.5},      # um "clipa" curto no meio do tiroteio
            condition_on_previous_text=False, hotwords=" ".join(cfg["gatilhos"]) if dica else None)
        for s in segmentos:
            for p in s.words or []:
                a, b = base + float(p.start), base + float(p.end)
                if inicio <= (a + b) / 2 < fim:
                    palavras.append([round(a, 2), round(b, 2), p.word.strip(), round(float(p.probability), 2)])
    return palavras


def transcrever(video, total, cfg, dica=False):
    """Gravação completa, em blocos de 5 min para poupar memória e deixar a live passar na frente."""
    trabalho["texto"] = "Carregando o reconhecimento de voz (na primeira vez ele é baixado)"
    palavras, inicio = [], 0
    while inicio < total:
        palavras += ouvir(video, inicio, inicio + 300, cfg, dica=dica)
        inicio += 300
        trabalho.update(texto="Segunda escuta, procurando o que passou batido" if dica else f"Ouvindo {video.name}",
                        progresso=min(1, inicio / total))
    return palavras


CERTEZA = 0.6
FALAS_COMUNS = {"clipe", "clipes", "clips"}      # parecem o gatilho, mas são outra coisa
SOA_COMO_CLIPA = {"quipa", "kipa", "equipa", "tipa", "pipa", "clique"}
# existem de verdade na conversa: só viram clipe se a segunda escuta, sem dica, ouvir o gatilho
PALAVRAS_REAIS = {"clica", "clicar", "clique", "clima", "limpa", "limpar", "culpa", "culpar", "equipa", "tipa", "pipa"}
# "esse clipe ficou bom" é conversa; "clipe!" ou "clipe isso" é pedido
ANTES_DE_CLIPE = set("o um esse este aquele nesse neste desse deste do no ao pelo meu seu teu nosso cada outro primeiro "
                     "ultimo proximo melhor video qual que algum nenhum novo bom belo mais de por".split())
ANTES_DE_CLIPAR = set("de pra para como consigo consegue esqueci sabe posso".split())


def achar_gatilhos(palavras, gatilhos, parecidos=False):
    """[(momento, frase dita, certeza)]. Com parecidos, aceita o que só soa como o gatilho."""
    fala = [(p[0], normalizar(p[2]), p[3] if len(p) > 3 else 0.0) for p in palavras]
    fala = [x for x in fala if x[1]]
    frases = [normalizar(g).split() for g in gatilhos if normalizar(g)]

    def igual(dita, alvo):
        if dita == alvo:
            return 1.0
        if parecidos and dita not in FALAS_COMUNS and (
                dita in SOA_COMO_CLIPA and alvo == "clipa" or difflib.SequenceMatcher(None, dita, alvo).ratio() >= 0.75):
            return 0.0      # serve de candidato, mas precisa ser conferido
        return None
    achados = []
    for i in range(len(fala)):
        conversa = {"clipe": ANTES_DE_CLIPE, "clipar": ANTES_DE_CLIPAR}.get(fala[i][1], ())
        if i and fala[i][0] - fala[i - 1][0] < 1.5 and fala[i - 1][1] in conversa:
            continue
        melhor = None
        for f in frases:
            trecho = fala[i:i + len(f)]
            notas = [igual(x[1], alvo) for x, alvo in zip(trecho, f)]
            if len(trecho) == len(f) and None not in notas:
                certeza = min(n * x[2] for n, x in zip(notas, trecho))
                if not melhor or certeza > melhor[2]:
                    melhor = (fala[i][0], " ".join(x[1] for x in trecho), certeza)
        if melhor:
            achados.append(melhor)
    return achados


def conferir_gatilho(video, t, dito, cfg):
    """Escuta de novo só o pedacinho: "sim", "talvez" (vai para você decidir) ou "nao"."""
    def ouvi(antes, depois, dica):
        perto = ouvir(video, max(0, t - antes), t + depois, cfg, folga=1, dica=dica)
        return max((c for _, _, c in achar_gatilhos(perto, cfg["gatilhos"])), default=-1)
    if ouvi(2, 2.5, False) >= CERTEZA:
        return "sim"
    com_dica = ouvi(2, 2.5, True)      # a dica faz ouvir demais, então precisa confirmar em outra janela
    if com_dica >= CERTEZA and not PALAVRAS_REAIS & set(dito.split()) and ouvi(4, 1.5, True) >= CERTEZA:
        return "sim"
    return "talvez" if com_dica >= 0 else "nao"


def momentos_falados(video, palavras, cfg, conferidos, duvidas=None):
    """Momentos em que você realmente disse a palavra. O que só pareceu vai para duvidas, para você decidir."""
    aceitos = []
    for t, dito, certeza in achar_gatilhos(palavras, cfg["gatilhos"], parecidos=True):
        if t not in conferidos:
            nota = "sim" if certeza >= CERTEZA else conferir_gatilho(video, t, dito, cfg)
            ok = conferidos[t] = nota == "sim"
            if nota == "talvez" and duvidas is not None:
                duvidas.append([t, dito])
            print(f"Palavra em {int(t) // 3600}:{int(t) // 60 % 60:02}:{int(t) % 60:02}: \"{dito}\" "
                  f"({certeza:.0%}) {'aceita' if ok else 'ignorada'}", flush=True)
        if conferidos[t] and (not aceitos or t - aceitos[-1] >= cfg["intervalo_minimo"]):
            aceitos.append(t)
    return aceitos


# ---------------------------------------------------------------- vídeo

def tempo_ass(s):
    cs = max(0, round(s * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


LEGENDA_PADRAO = {"cor": "#FFE14D", "tam": 84, "y": 0.396}


def cor_ass(c):
    """#RRGGBB da página vira &HBBGGRR& da legenda."""
    return f"&H{c[5:7]}{c[3:5]}{c[1:3]}&".upper()


def criar_legenda(palavras, inicio, fim, destino, formato="vertical", legenda=None, textos=()):
    """Legenda de até 3 palavras, com a palavra falada em destaque, e os textos postos no editor."""
    larg, alt = (1920, 1080) if formato == "tela" else (1080, 1920)
    linhas = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {larg}", f"PlayResY: {alt}", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, "
        "Outline, Shadow, Alignment, MarginL, MarginR, MarginV",
        "Style: P,Arial,84,&H00FFFFFF,&H00000000,&H00000000,-1,1,7,0,5,70,70,0",
        "Style: F,Arial,84,&H00FFFFFF,&H00000000,&H00000000,-1,3,14,0,5,70,70,0", "",
        "[Events]", "Format: Layer, Start, End, Style, Text",
    ]
    vazio = len(linhas)
    if legenda:
        fala = [(max(a, inicio) - inicio, min(b, fim) - inicio, re.sub(r"[{}\\]", "", t))
                for a, b, t, *_ in palavras if b > inicio and a < fim]
        grupos = []
        for p in fala:
            g = grupos[-1] if grupos else None
            if g and len(g) < 3 and p[0] - g[-1][1] < 0.6 and g[-1][2][-1:] not in ".?!":
                g.append(p)
            else:
                grupos.append([p])
        jeito = f"\\pos({larg // 2},{round(alt * legenda['y'])})\\fs{legenda['tam']}\\bord{legenda['tam'] / 12:.1f}"
        for n, g in enumerate(grupos):
            for i, (a, b, _) in enumerate(g):
                limite = grupos[n + 1][0][0] if n + 1 < len(grupos) else fim - inicio
                ate = g[i + 1][0] if i + 1 < len(g) else min(b + 0.25, limite)
                if ate <= a:
                    continue
                texto = " ".join(f"{{\\c{cor_ass(legenda['cor'])}}}{t.upper()}{{\\c&HFFFFFF&}}" if j == i
                                 else t.upper() for j, (_, _, t) in enumerate(g))
                linhas.append(f"Dialogue: 0,{tempo_ass(a)},{tempo_ass(ate)},P,{{{jeito}}}{texto}")
    for x in textos:
        a, b = max(0, x["de"] - inicio), min(fim, x["ate"]) - inicio
        if b <= a:
            continue
        conteudo = "\\N".join(re.sub(r"[{}\\]", "", t) for t in x["texto"].split("\n"))
        borda = 14 if x["fundo"] else x["tam"] / 12
        linhas.append(f"Dialogue: 1,{tempo_ass(a)},{tempo_ass(b)},{'F' if x['fundo'] else 'P'},"
                      f"{{\\q2\\pos({round(larg * x['x'])},{round(alt * x['y'])})\\fs{x['tam']}\\bord{borda:.1f}"
                      f"\\c{cor_ass(x['cor'])}\\fad(120,120)}}{conteudo}")
    destino.write_text("\n".join(linhas), encoding="utf-8")
    return len(linhas) > vazio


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


REACOES = set("caramba nossa mano uau wow aaa ah oh opa boa bora vamo vamos isso ace clutch meu deus acredito "
              "caraca eita puts socorro olha toma chupa lindo absurdo loucura insano cara".split())


def corrigir_fala(palavras, correcoes):
    """Aplica as correções feitas na página. A chave é o instante da palavra; texto vazio apaga."""
    certas = []
    for p in palavras:
        novo = (correcoes or {}).get(f"{p[0]:.2f}")
        if novo is None:
            certas.append(p)
        elif novo.strip():
            certas.append([p[0], p[1], novo.strip(), *p[3:]])
    return certas


def achar_reacoes(video, inicio, fim, palavras, cfg):
    """Trechos [começo, fim] em que a voz sobe bem acima do normal do clipe: gritos, sustos, comemorações."""
    import numpy as np
    try:
        bruto = rodar_ffmpeg(["-ss", f"{inicio:.2f}", "-t", f"{fim - inicio:.2f}", "-i", str(video),
                              "-map", f"0:a:{cfg['faixa_microfone']}", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"])
    except RuntimeError:
        return []
    audio = np.frombuffer(bruto, np.int16).astype(np.float32) / 32768
    janela = 4000      # um quarto de segundo
    n = len(audio) // janela
    if n < 12:
        return []
    db = 20 * np.log10(np.sqrt((audio[:n * janela].reshape(n, janela) ** 2).mean(axis=1)) + 1e-5)
    normal = float(np.median(db))
    fala = [p for p in palavras if inicio - 0.5 <= p[0] <= fim]
    candidatos = []
    for i in range(n - 4):
        t = inicio + i / 4
        acima = float(db[i]) - normal
        ditas = [p for p in fala if p[0] - 0.4 <= t <= p[1] + 0.4]
        if not ditas and fala:
            continue      # barulho do jogo sem a sua voz junto
        bonus = 3 if any(p[2].endswith("!") or normalizar(p[2]) in REACOES for p in ditas) else 0
        if acima >= 4 and acima + bonus >= 7:
            candidatos.append((acima + bonus, t))
    escolhidos = []
    for _, t in sorted(candidatos, reverse=True):
        if len(escolhidos) >= min(4, max(1, int((fim - inicio) // 12))):
            break
        if all(abs(t - e) >= 5 for e in escolhidos):
            escolhidos.append(t)
    return [[round(max(inicio, t - 0.15), 2), round(min(fim, t + 1.6), 2)] for t in sorted(escolhidos)]


def aproximar(zooms, inicio, fim, forca, tamanho, taxa):
    """Filtro que aproxima rápido no começo de cada trecho e volta no fim."""
    partes = [f"clip(min((it-{a - inicio:.2f})/0.15\\,({b - inicio:.2f}-it)/0.3)\\,0\\,1)"
              for a, b in zooms if inicio <= a < b <= fim + 0.01]
    if not partes:
        return ""
    return (f",zoompan=z=1+{forca}*min(1\\,{'+'.join(partes)}):x=iw/2-iw/zoom/2:y=ih/2-ih/zoom/2:d=1:"
            f"s={tamanho}:fps={taxa},setsar=1")


def filtro_vertical(cfg, zoom_cam="", zoom_jogo="", quadro="dividido"):
    x, y, w, h = cfg["webcam"]
    pos = min(1, max(0, float(cfg["posicao_jogo"])))
    cobrir = "scale={0}:{1}:force_original_aspect_ratio=increase,crop={0}:{1}"
    if quadro == "jogo":
        return f"{cobrir.format(1080, 1920)}:(iw-1080)*{pos:.4f}:0,setsar=1{zoom_jogo},format=yuv420p"
    return (f"split[a][b];"
            f"[a]crop=iw*{w:.5f}:ih*{h:.5f}:iw*{x:.5f}:ih*{y:.5f},{cobrir.format(1080, 640)},setsar=1{zoom_cam}[cam];"
            f"[b]{cobrir.format(1080, 1280)}:(iw-1080)*{pos:.4f}:0,setsar=1{zoom_jogo}[jogo];"
            f"[cam][jogo]vstack,format=yuv420p")


def fundo_da_tela(formato):
    import artes
    arte = artes.TELA if formato == "tela" else artes.VERTICAL
    arq = DADOS / f"fundo_{formato}_{len(arte)}.jpg"
    if not arq.exists():
        tmp = arq.with_name(f"{secrets.token_hex(4)}.tmp")
        tmp.write_bytes(base64.b64decode(arte))
        os.replace(tmp, arq)
    return arq


def criar_texto_da_tela(cfg, formato, segundos, destino):
    """Os três textos da telinha: frase, canal em destaque e chamada."""
    larg, alt, centro, linhas_y, cabe = (1920, 1080, 1410, (385, 525, 665), 800) if formato == "tela" \
        else (1080, 1920, 540, (1235, 1375, 1515), 900)

    def limpo(t):
        return re.sub(r"[{}\\\\\n\r]", "", str(t)).strip()[:60]
    canal = limpo(cfg["texto_canal"]) or f"kick.com/{cfg['canal'] or 'seucanal'}"
    textos = (limpo(cfg["texto_cima"]), canal, limpo(cfg["texto_baixo"]))
    linhas = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {larg}", f"PlayResY: {alt}", "WrapStyle: 2", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, "
        "Outline, Shadow, Alignment, MarginL, MarginR, MarginV",
        "Style: T,Bahnschrift,66,&H00EAF6FF,&H000A0312,&H00000000,-1,1,4,0,5,0,0,0",
        "Style: C,Bahnschrift,118,&H000A0312,&H005CC9FF,&H005CC9FF,-1,3,20,0,5,0,0,0", "",
        "[Events]", "Format: Layer, Start, End, Style, Text",
    ]
    for i, (t, y) in enumerate(zip(textos, linhas_y)):
        if t:
            tamanho = min(118 if i == 1 else 66, int(cabe / (0.52 * len(t))))
            entra = i * 120
            linhas.append(f"Dialogue: 0,{tempo_ass(0)},{tempo_ass(segundos)},{'C' if i == 1 else 'T'},"
                          f"{{\\move({centro},{y + 40},{centro},{y},{entra},{entra + 260})\\fs{tamanho}"
                          f"\\fade(255,0,0,{entra},{entra + 260},99999,99999)}}{t}")
    destino.write_text("\n".join(linhas), encoding="utf-8")


def tela_de_exemplo(cfg, formato):
    """Imagem da telinha para conferir os textos na página."""
    ass = DADOS / f"exemplo_{secrets.token_hex(4)}.ass"
    try:
        criar_texto_da_tela(cfg, formato, 5, ass)
        return rodar_ffmpeg(["-loop", "1", "-framerate", "10", "-t", "2", "-i", str(fundo_da_tela(formato)),
                             "-vf", f"ass={ass.name},select='gte(t,1.5)',scale=-2:{540 if formato == 'tela' else 960}",
                             "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"], pasta=DADOS)
    finally:
        ass.unlink(missing_ok=True)


def telas_do_clipe(cfg, formato, usar):
    """[segundos da abertura, segundos do final]; zero é sem telinha."""
    if usar is None:
        usar = formato != "tela" or cfg["telas_na_cheia"]
    if not usar:
        return 0, 0
    return (min(6, max(1, float(cfg["abertura_seg"]))) if cfg["abertura"] else 0,
            min(8, max(1, float(cfg["final_seg"]))) if cfg["final"] else 0)


TIPOS_DE_SOM = (".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".flac")


def conferir_montagem(m, inicio, fim, formato, cfg):
    """Confere e completa o que veio do editor. Tempos são os da gravação; partes são o que fica no clipe."""
    m = m or {}

    def num(v, menor, maior, casas=3):
        return round(min(maior, max(menor, float(v))), casas)

    def cor(v, padrao):
        return v if re.fullmatch(r"#[0-9a-fA-F]{6}", str(v)) else padrao
    partes, antes = [], inicio
    for a, b, v in m.get("partes") or [[inicio, fim, 1]]:
        a, b = num(a, antes, fim), num(b, antes, fim)
        if b - a >= 0.2:
            partes.append([a, b, num(v, 0.5, 3, 2)])
            antes = b
    if not partes:
        raise ValueError("O clipe ficou vazio.")
    leg = {**LEGENDA_PADRAO, "ligada": bool(cfg["legendas"]) and formato != "tela", **(m.get("legenda") or {})}
    textos = [{"texto": str(x["texto"]).strip()[:200], "de": num(x["de"], inicio, fim), "ate": num(x["ate"], inicio, fim),
               "x": num(x["x"], 0, 1), "y": num(x["y"], 0, 1), "tam": int(num(x["tam"], 24, 260)),
               "cor": cor(x["cor"], "#FFFFFF"), "fundo": bool(x.get("fundo"))}
              for x in (m.get("textos") or [])[:20] if str(x["texto"]).strip()]
    sons = [{"arquivo": Path(str(x["arquivo"])).name, "entra": num(x["entra"], inicio, fim),
             "sai": num(x["sai"], inicio, fim), "de": num(x["de"], 0, 36000), "volume": num(x["volume"], 0, 1.5, 2),
             "abaixar": bool(x.get("abaixar"))} for x in (m.get("sons") or [])[:8] if float(x["sai"]) > float(x["entra"])]
    return {"partes": partes, "som": num(m.get("som", 1), 0, 2, 2), "sons": sons, "textos": textos,
            "legenda": {"ligada": bool(leg["ligada"]), "cor": cor(leg["cor"], "#FFE14D"),
                        "tam": int(num(leg["tam"], 40, 160)), "y": num(leg["y"], 0.05, 0.95)},
            "quadro": "jogo" if m.get("quadro") == "jogo" and formato != "tela" else "dividido"}


def no_clipe(t, partes):
    """Instante da gravação -> instante do clipe pronto, já sem os pedaços tirados e com a velocidade."""
    return sum((min(max(t, a), b) - a) / v for a, b, v in partes)


def baixar_na_fala(palavras, partes, t0):
    """Volume da música ao longo do tempo: cai para um terço enquanto você fala."""
    falas = []
    for p in palavras:
        a, b = no_clipe(p[0], partes) - t0, no_clipe(p[1], partes) - t0
        if b - a < 0.02 or b < 0:
            continue
        if falas and a - falas[-1][1] < 0.9:
            falas[-1][1] = max(b, falas[-1][1])
        else:
            falas.append([a, b])
    soma = "+".join(f"clip(min((t-{a - 0.25:.2f})/0.25\\,({b + 0.5:.2f}-t)/0.5)\\,0\\,1)" for a, b in falas[:60])
    return f",volume='1-0.67*min(1\\,{soma})':eval=frame" if soma else ""


def renderizar(video, inicio, fim, palavras, cfg, destino, formato="vertical", usar_telas=None,
               zooms=(), montagem=None):
    """Monta o arquivo e devolve quantos segundos a abertura ocupa."""
    m = conferir_montagem(montagem, inicio, fim, formato, cfg)
    partes = m["partes"]
    nome_ass = destino.stem + ".ass"
    temporarios = [destino.parent / nome_ass]
    with av.open(str(video)) as c:
        taxa = min(60, round(float(c.streams.video[0].average_rate or 30)) or 30)
        tem_som = bool(c.streams.audio)
    # imagem e som cortados pelo relógio da gravação, com folga antes. Alinhar cada um pelo próprio começo
    # deixava o som até um segundo fora da imagem, conforme o ponto do corte
    base = max(0, inicio - 8)
    corte = f"start={inicio - base:.3f}:end={fim - base:.3f}"
    filtro = (f"[0:v]fps={taxa}:start_time=0,settb=1/{taxa},trim={corte},"
              f"setpts=PTS-{inicio - base:.3f}/TB,")
    if formato == "tela":
        filtro += ("scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:-1:-1,setsar=1" +
                   aproximar(zooms, inicio, fim, 0.15, "1920x1080", taxa) + ",format=yuv420p")
    else:
        inteiro = m["quadro"] == "jogo"
        filtro += filtro_vertical(cfg, aproximar(zooms, inicio, fim, 0.3, "1080x640", taxa),
                                  aproximar(zooms, inicio, fim, 0.15, "1080x1920" if inteiro else "1080x1280", taxa),
                                  m["quadro"])
    if criar_legenda(palavras, inicio, fim, temporarios[0], formato, m["legenda"] if m["legenda"]["ligada"] else None,
                     m["textos"]):
        filtro += f",ass={nome_ass}"
    abertura, final = telas_do_clipe(cfg, formato, usar_telas)
    entradas = ["-ss", f"{base:.3f}", "-t", f"{fim - base + 0.5:.3f}", "-i", str(video.resolve())]
    filtro += f",fps={taxa},settb=1/{taxa},setpts=PTS-STARTPTS[vb]"
    som = (f"[0:a:0]aresample=48000:async=1:first_pts=0,apad,atrim={corte},"
           f"asetpts=PTS-{inicio - base:.3f}/TB") if tem_som else \
        f"anullsrc=r=48000:cl=stereo,atrim=0:{fim - inicio:.2f}"
    estereo = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    filtro += f";{som},{estereo},volume={m['som']}[ab]"
    n = len(partes)
    if partes == [[inicio, fim, 1]]:
        filtro += ";[vb]null[v1];[ab]anull[as]"
    else:      # tudo o que está na imagem já foi posto; agora é só tirar pedaços e mudar a velocidade
        filtro += f";[vb]split={n}" + "".join(f"[vp{i}]" for i in range(n))
        filtro += f";[ab]asplit={n}" + "".join(f"[ap{i}]" for i in range(n))
        for i, (a, b, v) in enumerate(partes):
            a, b = a - inicio, b - inicio
            filtro += (f";[vp{i}]trim={a:.3f}:{b:.3f},setpts=(PTS-{a:.3f}/TB)/{v},fps={taxa},settb=1/{taxa}[vq{i}]"
                       f";[ap{i}]atrim={a:.3f}:{b:.3f},asetpts=PTS-{a:.3f}/TB{f',atempo={v}' if v != 1 else ''}[aq{i}]")
        filtro += ";" + "".join(f"[vq{i}][aq{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v1][as]"
    telas = []
    for k, seg in ((0, abertura), (2, final)):
        if not seg:
            continue
        ass = destino.parent / f"{destino.stem}_{k}.ass"
        criar_texto_da_tela(cfg, formato, seg, ass)
        temporarios.append(ass)
        entradas += ["-loop", "1", "-framerate", str(taxa), "-t", str(seg), "-i",
                     str(fundo_da_tela(formato).resolve())]
        i = len(telas) + 1
        some = f",fade=t=out:st={seg - 0.3:.2f}:d=0.3" if k == 0 else ""
        filtro += (f";[{i}:v]ass={ass.name},setsar=1,fade=t=in:d=0.25{some},format=yuv420p,fps={taxa},"
                   f"settb=1/{taxa}[v{k}]"
                   f";anoisesrc=r=48000:c=pink:a=0.35:d={seg},bandpass=f=700:w=900,afade=t=in:d=0.18,"
                   f"afade=t=out:st=0.18:d=0.5,{estereo}[a{k}]")
        telas.append(k)
    i, postos = len(telas) + 1, ""
    for x in m["sons"]:
        arq = MUSICAS / x["arquivo"]
        t0, dura = no_clipe(x["entra"], partes), no_clipe(x["sai"], partes) - no_clipe(x["entra"], partes)
        if dura < 0.1 or not arq.is_file():
            continue
        entradas += ["-ss", f"{x['de']:.3f}", "-t", f"{dura + 0.2:.3f}", "-i", str(arq.resolve())]
        some = min(0.8, dura / 3)
        filtro += (f";[{i}:a:0]{estereo},asetpts=PTS-STARTPTS,atrim=0:{dura:.3f},volume={x['volume']}"
                   f"{baixar_na_fala(palavras, partes, t0) if x['abaixar'] else ''},"
                   f"afade=t=out:st={dura - some:.3f}:d={some:.3f},adelay={round(t0 * 1000)}:all=1[s{i}]")
        postos += f"[s{i}]"
        i += 1
    filtro += f";[as]{postos}amix=inputs={postos.count('[') + 1}:duration=first:normalize=0," if postos else ";[as]"
    filtro += "alimiter=limit=0.97:level=0[a1]"      # som somado não pode estourar
    ordem = sorted(telas + [1])
    filtro += ";" + "".join(f"[v{k}][a{k}]" for k in ordem) + f"concat=n={len(ordem)}:v=1:a=1[v][a]"
    tmp = destino.with_name(destino.stem + ".parcial.mp4")
    temporarios.append(tmp)
    try:
        rodar_ffmpeg([*entradas, "-filter_complex", filtro, "-map", "[v]", "-map", "[a]",
                      *codificador(), "-maxrate", "12M", "-bufsize", "24M", "-c:a", "aac", "-b:a", "160k",
                      "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(tmp)], pasta=destino.parent)
        os.replace(tmp, destino)
    finally:
        for t in temporarios:
            t.unlink(missing_ok=True)
    return abertura


def arquivo_transcricao(video):
    fixo = estado()["videos"].get(video.name, {}).get("fala")     # gravada ao vivo: o arquivo mudava de tamanho
    if fixo:
        return DADOS / fixo
    s = video.stat()
    chave = hashlib.sha1(f"{video.name}|{s.st_size}|{int(s.st_mtime)}".encode()).hexdigest()[:16]
    return DADOS / f"fala_{chave}.json"


def formatos_de(escolha):
    return {"ambos": ["vertical", "tela"], "tela": ["tela"]}.get(escolha, ["vertical"])


def criar_clipe(video, t, palavras, cfg, total, trecho=None, formato=None, origem="voz", zooms=None,
                montagem=None, correcoes=None, extras=None):
    """Monta o clipe. Sem trecho, usa os segundos anteriores ao momento t."""
    fim = trecho[1] if trecho else max(1, t - cfg["margem_gatilho"])
    inicio = trecho[0] if trecho else max(0, fim - cfg["segundos_antes"])
    perto = [p[2] for p in palavras if t - 3 <= p[0] <= t + 2]
    ouvido = " ".join(perto)[:160] if origem in ("voz", "duvida") else ""
    manual = zooms is not None
    if not manual:
        zooms = achar_reacoes(video, inicio, fim, palavras, cfg) if cfg["zoom"] else []
    fala = corrigir_fala(palavras, correcoes)
    prontos = []
    for f in formatos_de(formato or cfg["formato"]):
        chave = secrets.token_hex(6)
        prontos.append((chave, f, renderizar(video, inicio, fim, fala, cfg, CLIPES / f"{chave}.mp4", f,
                                              zooms=zooms, montagem=montagem)))
    for chave, f, abertura in prontos:
        mudar("clipes", chave, video=video.name, gatilho=t, inicio=round(inicio, 1), fim=round(fim, 1), total=total,
              situacao="revisar", legenda=cfg["hashtags"], versao=1, envios={}, criado=time.time(), formato=f,
              origem=origem, ouvido=ouvido, abertura=abertura, zooms=zooms,
              zoom_manual=manual, telas=any(telas_do_clipe(cfg, f, None)),
              **({"montagem": montagem, "dura": round(no_clipe(fim, montagem["partes"]), 1)} if montagem else {}),
              **({"correcoes": correcoes} if correcoes else {}), **(extras or {}))


def segunda_escuta(video, total, cfg, cache, achados):
    """Ouve a live toda procurando a palavra de propósito. Acha mais e erra mais: por isso vai para Em dúvida."""
    arq = cache.with_name(f"{cache.stem}_dica2.json")
    if arq.exists():
        palavras = json.loads(arq.read_text(encoding="utf-8"))
    else:
        palavras = transcrever(video, total, cfg, dica=True)
        gravar(arq, palavras)
    return [[t, dito] for t, dito, _ in achar_gatilhos(palavras, cfg["gatilhos"])
            if all(abs(t - a) > 3 for a in achados)]


MAX_DUVIDAS = 15      # clipes em dúvida por live; o resto fica só na lista da aba Lives


def processar(nome, caprichar=False, recuperar=False):
    """caprichar escuta duas vezes. recuperar, do botão Procurar de novo, traz de volta descartados que valem."""
    cfg = config()
    video = listar_videos()[nome]
    total = duracao(video)
    cache = arquivo_transcricao(video)
    palavras = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else None
    if palavras is None or any(len(p) < 4 for p in palavras):      # o formato antigo ouvia "clipa" no barulho
        palavras = transcrever(video, total, cfg)
        gravar(cache, palavras)
    duvidas, falhas = [], []
    trabalho["texto"] = "Conferindo os pedidos de clipe"
    momentos = momentos_falados(video, palavras, cfg, {}, duvidas)

    def montar(t, origem, fala):
        """"novo", "voltou" ou None, quando o clipe já existe ou você já descartou."""
        if any(abs(t - x) < 2 for x in estado()["videos"].get(nome, {}).get("apagados", [])):
            return None      # você já excluiu este da lixeira
        fim = t - cfg["margem_gatilho"]
        iguais = {k: c for k, c in estado()["clipes"].items()
                  if c["video"] == nome and c.get("origem") != "highlight" and (
            abs(t - c["gatilho"]) < 2 if c.get("origem", "voz") in ("voz", "duvida") else abs(fim - c["fim"]) < 2)}
        if not iguais:
            try:
                criar_clipe(video, t, fala, cfg, total, origem=origem)
            except Exception as e:      # um clipe com problema não pode derrubar os outros
                traceback.print_exc()
                falhas.append(str(e))
                return None
            return "novo"
        if recuperar and all(c["situacao"] == "descartado" for c in iguais.values()) and (
                origem == "voz" or all(c.get("origem", "voz") == "voz" for c in iguais.values())):
            for k in iguais:
                mudar("clipes", k, situacao="revisar", origem=origem, criado=time.time())
            return "voltou"
        if origem == "voz":      # antes era dúvida, agora é certeza
            for k, c in iguais.items():
                if c.get("origem") == "duvida" and c["situacao"] == "revisar":
                    mudar("clipes", k, origem="voz")

    feitos = []
    for n, t in enumerate(momentos):
        trabalho.update(texto=f"Montando o clipe {n + 1} de {len(momentos)}", progresso=n / len(momentos))
        feitos.append(montar(t, "voz", palavras))
    if caprichar:
        for t, dito in segunda_escuta(video, total, cfg, cache, momentos):
            if all(abs(t - d[0]) > 3 for d in duvidas):
                duvidas.append([t, dito])
        exatos = {normalizar(g) for g in cfg["gatilhos"]}
        escolhidos = []      # primeiro o que soou igual ao gatilho, depois "clica" e parecidos
        for t, dito in sorted(duvidas, key=lambda d: (normalizar(d[1]) not in exatos, d[0])):
            if len(escolhidos) < MAX_DUVIDAS and all(abs(t - x[0]) >= cfg["intervalo_minimo"] for x in escolhidos):
                escolhidos.append((t, dito))
        for n, (t, dito) in enumerate(sorted(escolhidos)):
            trabalho.update(texto=f"Montando o clipe em dúvida {n + 1} de {len(escolhidos)}",
                            progresso=n / len(escolhidos))
            montar(t, "duvida", palavras)
    mudar("videos", nome, situacao="pronto", encontrados=len(momentos), novos=feitos.count("novo"),
          voltaram=feitos.count("voltou"), duvidas=sorted(duvidas)[:60])
    if falhas:
        trabalho["erro"] = f"{len(falhas)} clipe(s) falharam ao montar. {falhas[0]}"


def procurar_jogadas(nome):
    """Acha as suas kills na live e guarda. Agrupar e filtrar é na página, sem ler o vídeo de novo."""
    import jogadas
    mudar("videos", nome, kills_situacao="fazendo")
    try:
        kills = jogadas.procurar(listar_videos()[nome], lambda p: trabalho.update(
            texto=f"Procurando suas kills: {p:.0%}", progresso=p))
        mudar("videos", nome, kills=kills, kills_situacao="pronto")
    except Exception:
        mudar("videos", nome, kills_situacao="erro")
        raise


def trechos_da_jogada(kills, total, h):
    """O que fica no vídeo: um pouco antes e depois de cada kill, tirando o tempo parado no meio."""
    partes = []
    for n, t in enumerate(kills):
        a, b = max(0, t - (h["antes"] if n == 0 else min(h["antes"], 2.5))), min(total, t + h["depois"])
        if partes and (a <= partes[-1][1] + 0.5 or not h["cortar"]):
            partes[-1][1] = max(b, partes[-1][1])
        else:
            partes.append([a, b])
    return [[round(a, 2), round(b, 2)] for a, b in partes]


def unir_trechos(video, pedacos):
    """Junta trechos distantes da live em uma gravação só, com folga em volta para você ajustar no editor."""
    destino = MONTAGENS / f"montagem_{secrets.token_hex(4)}.mp4"
    with av.open(str(video)) as c:
        taxa = min(60, round(float(c.streams.video[0].average_rate or 30)) or 30)
    entradas, filtro = [], ""
    for n, (a, b) in enumerate(pedacos):
        base = max(0, a - 8)      # mesmo cuidado do clipe: imagem e som cortados pelo mesmo relógio
        corte = f"start={a - base:.3f}:end={b - base:.3f}"
        entradas += ["-ss", f"{base:.3f}", "-t", f"{b - base + 0.5:.3f}", "-i", str(video.resolve())]
        filtro += (f"[{n}:v]fps={taxa}:start_time=0,settb=1/{taxa},trim={corte},setpts=PTS-{a - base:.3f}/TB,"
                   f"scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:-1:-1,setsar=1,format=yuv420p[v{n}];"
                   f"[{n}:a:0]aresample=48000:async=1:first_pts=0,apad,atrim={corte},asetpts=PTS-{a - base:.3f}/TB,"
                   f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{n}];")
    filtro += "".join(f"[v{n}][a{n}]" for n in range(len(pedacos))) + f"concat=n={len(pedacos)}:v=1:a=1[v][a]"
    tmp = destino.with_suffix(".parcial")
    try:
        rodar_ffmpeg([*entradas, "-filter_complex", filtro, "-map", "[v]", "-map", "[a]", *codificador(),
                      "-g", str(taxa), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-f", "mp4", str(tmp)])
        os.replace(tmp, destino)
    finally:
        tmp.unlink(missing_ok=True)
    return destino


def criar_highlight(nome, lista):
    """Uma ou mais jogadas (listas de instantes de kill) viram um vídeo, já cortado e pronto para editar."""
    video, cfg = listar_videos()[nome], config()
    h = {**CONFIG_PADRAO["highlights"], **cfg["highlights"]}
    total = duracao(video)
    conhecidas = {k["t"]: k for k in estado()["videos"].get(nome, {}).get("kills", [])}
    lista = sorted(sorted(j) for j in lista)
    kills = [t for j in lista for t in j]
    trabalho.update(texto="Montando o highlight", progresso=0.2)
    fala = arquivo_transcricao(video)
    palavras = json.loads(fala.read_text(encoding="utf-8")) if fala.exists() else []
    partes = [p for j in lista for p in trechos_da_jogada(j, total, h)]
    origem = video
    if len(lista) > 1:
        pedacos = []
        for a, b in partes:
            a, b = round(max(0, a - 2), 2), round(min(total, b + 2), 2)
            if pedacos and pedacos[-1][0] <= a <= pedacos[-1][1]:
                pedacos[-1][1] = max(b, pedacos[-1][1])
            else:
                pedacos.append([a, b])
        if sum(b - a for a, b in pedacos) > 175:
            raise ValueError("São jogadas demais para um vídeo só. Escolha menos: o limite é de uns 3 minutos.")
        origem = unir_trechos(video, pedacos)
        inicios = [sum(b - a for a, b in pedacos[:n]) for n in range(len(pedacos))]

        def novo(t):      # instante na live -> instante na montagem
            return next(i + t - a for i, (a, b) in zip(inicios, pedacos) if a - 0.01 <= t <= b + 0.01)
        palavras = [[round(i + p[0] - a, 2), round(i + p[1] - a, 2), *p[2:]] for i, (a, b) in zip(inicios, pedacos)
                    for p in palavras if a <= p[0] and p[1] <= b]
        gravar(arquivo_transcricao(origem), palavras)
        partes = [[round(novo(a), 2), round(novo(b), 2)] for a, b in partes]
        instantes = [round(novo(t), 2) for t in kills]
        total = duracao(origem)
    else:
        instantes = kills
    partes = [[a, min(b, total)] for a, b in partes]
    inicio, fim = partes[0][0], partes[-1][1]
    if fim - inicio > 180:
        raise ValueError("Essa jogada passa de 3 minutos. Diminua o tempo para juntar kills.")
    formato = "tela" if h["formato"] == "tela" else "vertical"
    montagem = conferir_montagem({"partes": [[a, b, 1] for a, b in partes], "legenda": {"ligada": False},
                                  "quadro": "jogo" if h["formato"] == "jogo" else "dividido"}, inicio, fim, formato, cfg)
    zooms = [[round(max(inicio, t - 0.1), 2), round(min(fim, t + 0.8), 2)] for t in instantes] if h["zoom"] else []
    hs = sum(bool(conhecidas.get(t, {}).get("hs")) for t in kills)
    titulo = f"{len(kills)} kill{'s' if len(kills) > 1 else ''}, {hs} HS"
    criar_clipe(origem, inicio, palavras, {**cfg, "hashtags": h["hashtags"]}, total, (inicio, fim), formato, "highlight",
                zooms[:20], montagem, extras={"titulo": titulo, "live": nome, "kills": kills})


def excluir_de_vez(ids):
    """Apaga do disco o que está na lixeira. A cópia que você salvou em aprovados e a live não são tocadas."""
    quantos, presos = 0, 0
    with trava:
        e = estado()
        for k in ids:
            c = e["clipes"].get(k)
            if not c or c["situacao"] != "descartado" or not re.fullmatch(r"[0-9a-f]{12}", k):
                continue
            montada = MONTAGENS / c["video"]
            sozinha = montada.is_file() and not any(
                o["video"] == c["video"] for j, o in e["clipes"].items() if j != k)
            try:
                (CLIPES / f"{k}.mp4").unlink(missing_ok=True)
                if sozinha:
                    arquivo_transcricao(montada).unlink(missing_ok=True)
                    montada.unlink()
            except OSError:      # o Windows não apaga um vídeo que ainda está aberto
                presos += 1
                continue
            if c.get("origem", "voz") in ("voz", "duvida") and c["video"] in e["videos"]:
                e["videos"][c["video"]].setdefault("apagados", []).append(c["gatilho"])      # não volta ao procurar de novo
            del e["clipes"][k]
            quantos += 1
        gravar(DADOS / "estado.json", e)
    if presos:
        raise ValueError(f"{presos} vídeo(s) ainda estão abertos. Pause o que estiver tocando e tente de novo.")
    return {"quantos": quantos}


def fala_do_clipe(video, inicio, fim):
    """Palavras do trecho. Numa live em andamento, ou nunca ouvida, escuta só esse pedaço."""
    cache = arquivo_transcricao(video)
    if cache.exists():
        with trava:
            palavras = json.loads(cache.read_text(encoding="utf-8"))
        if palavras and palavras[-1][1] >= fim - 1 or not aovivo["gravando"]:
            return palavras
    return ouvir(video, inicio, fim, config())


def musicas():
    """Biblioteca de sons do editor: os arquivos da pasta musicas."""
    achadas = []
    for p in sorted(MUSICAS.iterdir(), key=lambda p: p.name.lower()):
        if p.suffix.lower() in TIPOS_DE_SOM:
            try:
                achadas.append({"arquivo": p.name, "nome": p.stem, "dura": duracao_guardada(p)})
            except OSError:
                pass
    return achadas


def guardar_musica(nome, entrada, tamanho):
    """Recebe um som do seu PC e só guarda se for áudio de verdade."""
    nome = re.sub(r"[^\w .()-]", "", Path(nome.replace("\\", "/")).name).strip(" .")[-90:]
    if Path(nome).suffix.lower() not in TIPOS_DE_SOM:
        raise ValueError("Use um arquivo de áudio: MP3, M4A, WAV, OGG, AAC ou FLAC.")
    if not 0 < tamanho <= 80_000_000:
        raise ValueError("O arquivo pode ter até 80 MB.")
    tmp = MUSICAS / f"{secrets.token_hex(4)}.tmp"
    try:
        with tmp.open("wb") as f:
            while tamanho > 0 and (dados := entrada.read(min(tamanho, 1 << 18))):
                f.write(dados)
                tamanho -= len(dados)
        try:
            with av.open(str(tmp)) as c:
                tem = bool(c.streams.audio) and next(c.decode(audio=0), None)
        except Exception:
            tem = None
        if not tem:
            raise ValueError("Não consegui ler esse arquivo como áudio.")
        os.replace(tmp, MUSICAS / nome)
    finally:
        tmp.unlink(missing_ok=True)
    return {"arquivo": nome}


_trava_editor = threading.Lock()


def previa_do_editor(video, a, b):
    """Cópia leve do trecho, sem corte nem efeito: o editor desenha o resto por cima, na hora."""
    import numpy as np
    chave = hashlib.sha1(f"{video.name}|{a}|{b}|2".encode()).hexdigest()[:16]
    mp4, jpg, onda = (DADOS / f"editor_{chave}.{x}" for x in ("mp4", "jpg", "json"))
    with _trava_editor:
        if not onda.exists():
            tmp = DADOS / f"editor_{chave}.parcial.mp4"
            with av.open(str(video)) as c:
                som = ["-af", "aresample=48000:async=1:first_pts=0,apad", "-c:a", "aac", "-b:a", "128k", "-ac", "2"] \
                    if c.streams.audio else []
            rodar_ffmpeg(["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(video), "-map", "0:v:0", "-map", "0:a:0?",
                          "-vf", "fps=30:start_time=0,scale=-2:540,format=yuv420p", "-c:v", "libx264",
                          "-preset", "ultrafast", "-crf", "24", "-g", "15", *som, "-t", f"{b - a:.3f}",
                          "-movflags", "+faststart", str(tmp)])
            os.replace(tmp, mp4)
            rodar_ffmpeg(["-i", str(mp4), "-vf", f"fps=24/{b - a:.3f},scale=96:54,tile=24x1", "-frames:v", "1",
                          "-q:v", "5", str(jpg)])
            altura = []
            if som:
                pcm = np.abs(np.frombuffer(rodar_ffmpeg(["-i", str(mp4), "-map", "0:a:0", "-ac", "1", "-ar", "8000",
                                                         "-f", "s16le", "-"]), np.int16).astype(np.float32)) / 32768
                n = len(pcm) // 800
                altura = [round(float(x), 2) for x in pcm[:n * 800].reshape(n, 800).max(axis=1)]
            gravar(onda, altura)
        os.utime(onda)
        velhos = sorted(DADOS.glob("editor_*.json"), key=lambda p: -p.stat().st_mtime)[8:]
        for v in velhos:
            for x in (".mp4", ".jpg", ".json"):
                try:
                    v.with_suffix(x).unlink(missing_ok=True)
                except OSError:      # ainda aberto no navegador
                    pass
        return chave, json.loads(onda.read_text(encoding="utf-8"))


def edicao(chave):
    """Tudo de que o editor precisa: o trecho com folga dos dois lados, a fala e a montagem atual."""
    c = estado()["clipes"][chave]
    video = gravacao(c["video"])
    if not video:
        raise ValueError("A gravação original não está mais na pasta, então não dá para editar este clipe.")
    cfg, formato = config(), c.get("formato", "vertical")
    a = round(max(0, c["inicio"] - 20), 1)
    b = round(min(duracao(video), c["fim"] + 20), 1)
    certas = c.get("correcoes", {})
    palavras = [{"chave": f"{p[0]:.2f}", "t": p[0], "fim": p[1], "texto": certas.get(f"{p[0]:.2f}", p[2]),
                 "ouvido": p[2]} for p in fala_do_clipe(video, a, b) if p[1] > a and p[0] < b]
    previa_id, onda = previa_do_editor(video, a, b)
    return {"a": a, "b": b, "previa": previa_id, "onda": onda, "palavras": palavras, "zooms": c.get("zooms", []),
            "montagem": conferir_montagem(c.get("montagem"), c["inicio"], c["fim"], formato, cfg),
            "webcam": cfg["webcam"], "posicao": cfg["posicao_jogo"], "musicas": musicas()}


def ajustar(chave, inicio, fim, telas=None, zooms=None, correcoes=None, montagem=None):
    c = estado()["clipes"][chave]
    video = gravacao(c["video"])
    if not video:
        raise RuntimeError("A gravação original não está mais na pasta, então não dá para refazer o corte.")
    trabalho.update(texto="Montando a edição", progresso=0.3)
    if correcoes is None:
        correcoes = c.get("correcoes", {})
    palavras = corrigir_fala(fala_do_clipe(video, inicio, fim), correcoes)
    cfg, formato = config(), c.get("formato", "vertical")
    manual = zooms is not None or c.get("zoom_manual", False)
    if zooms is None:      # sem escolha sua: segue o layout
        zooms = c["zooms"] if manual else achar_reacoes(video, inicio, fim, palavras, cfg) if cfg["zoom"] else []
    montagem = montagem or c.get("montagem")      # refazer pelo layout mantém o que você editou
    abertura = renderizar(video, inicio, fim, palavras, cfg, CLIPES / f"{chave}.mp4", formato, telas, zooms, montagem)
    mudar("clipes", chave, inicio=inicio, fim=fim, abertura=abertura, zooms=zooms, zoom_manual=manual,
          correcoes=correcoes, telas=any(telas_do_clipe(cfg, formato, telas)), versao=c["versao"] + 1, situacao="revisar",
          **({"montagem": montagem, "dura": round(no_clipe(fim, montagem["partes"]), 1)} if montagem else {}))


# ---------------------------------------------------------------- busca de cenas

COMUNS = set("a o e os as um uma de do da dos das em no na nos nas que eu ele ela voce a gente me meu minha se com por "
             "para pra pro quando onde foi era ser ter tava estava estou to ai la mais muito isso esse essa aquela "
             "aquele hora momento cena parte clipe falei disse fala falando".split())
_buscador = None
_trava_busca = threading.Lock()
_vetores = {}


def ler_fala(video):
    arq = arquivo_transcricao(video)
    if not arq.exists():
        raise ValueError("Esta live ainda não foi ouvida. Clique em Gerar clipes nela, na aba Lives, e depois busque.")
    with trava:
        return json.loads(arq.read_text(encoding="utf-8"))


def horarios(texto, total):
    """Aceita 1:23:45, 12:30 (minutos ou horas, se couber) e 1h23m45s."""
    t = texto.strip().lower()
    if m := re.search(r"\b(\d{1,2}):(\d{2}):(\d{2})\b", t):
        achados = [int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])]
    elif m := re.search(r"\b(\d{1,3}):(\d{2})\b", t):
        achados = [int(m[1]) * 60 + int(m[2]), int(m[1]) * 3600 + int(m[2]) * 60]
    elif m := re.fullmatch(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?\s*(?:(\d+)\s*s)?", t):
        achados = [sum(int(v or 0) * k for v, k in zip(m.groups(), (3600, 60, 1)))] if any(m.groups()) else []
    else:
        achados = []
    return [a for a in dict.fromkeys(achados) if a < total]


def trechos_da_fala(palavras):
    """Divide a fala em frases pelas pausas e junta cada frase com a seguinte, para dar contexto."""
    frases = []
    for a, b, t, *_ in palavras:
        if frases and a - frases[-1][1] < 1.2 and b - frases[-1][0] < 10:
            frases[-1][1] = b
            frases[-1][2] += " " + t
        else:
            frases.append([a, b, t])
    trechos = []
    for i, (a, b, t) in enumerate(frases):
        prox = frases[i + 1] if i + 1 < len(frases) else None
        trechos.append((a, prox[1], f"{t} {prox[2]}") if prox and prox[0] - b < 8 else (a, b, t))
    return trechos


def vetores(textos):
    global _buscador
    import numpy as np
    try:
        from fastembed import TextEmbedding
    except ImportError:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "fastembed>=0.7"], capture_output=True,
                           timeout=600, creationflags=BAIXA_PRIORIDADE)
        if r.returncode:
            raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[-200:])
        importlib.invalidate_caches()
        from fastembed import TextEmbedding
    if not _buscador:
        _buscador = TextEmbedding("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
                                  cache_dir=str(DADOS / "modelo_busca"), cuda=False)
    v = np.array(list(_buscador.embed(textos, batch_size=64)), dtype=np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def semelhanca_de_palavra(busca, dita):
    if busca == dita:
        return 1.0
    if min(len(busca), len(dita)) >= 4:
        if busca[:5] == dita[:5]:
            return 0.85
        nota = difflib.SequenceMatcher(None, busca, dita).ratio()
        return nota if nota >= 0.8 else 0.0
    return 0.0


def buscar_cena(video, texto):
    total = duracao(video)
    if tempos := horarios(texto, total):
        return {"momentos": [{"inicio": max(0, t - 25), "fim": min(total, t + 15), "trecho": "", "t": t}
                             for t in tempos], "aviso": ""}
    trechos = trechos_da_fala(ler_fala(video))
    if not trechos:
        return {"momentos": [], "aviso": ""}
    termos = [p for p in normalizar(texto).split() if p not in COMUNS] or normalizar(texto).split()
    if not termos:
        raise ValueError("Escreva o que você lembra de ter falado na cena, ou o horário dela.")
    ditas = [set(normalizar(t).split()) for _, _, t in trechos]
    vocabulario = set().union(*ditas)
    pontos = [0.0] * len(trechos)
    for termo in termos:
        parecidas = {v: n for v in vocabulario if (n := semelhanca_de_palavra(termo, v))}
        for i, d in enumerate(ditas):
            pontos[i] += max((parecidas[v] for v in d & parecidas.keys()), default=0) / len(termos)
    sentido, aviso = [0.0] * len(trechos), ""
    try:
        with _trava_busca:
            chave = (video.name, len(trechos), trechos[-1])
            if chave not in _vetores:
                _vetores.clear()
                _vetores[chave] = vetores([t for _, _, t in trechos])
            sentido = (_vetores[chave] @ vetores([texto])[0]).tolist()
    except Exception as e:
        traceback.print_exc()
        aviso = f"A busca por sentido não abriu, então procurei só pelas palavras exatas ({str(e)[:120]})."
    ordem = sorted(range(len(trechos)), key=lambda i: -(pontos[i] + sentido[i]))
    momentos = []
    for i in ordem:
        a, b, t = trechos[i]
        if len(momentos) == 8 or (pontos[i] < 0.5 and sentido[i] < 0.4):
            break
        if all(abs(a - m["t"]) > 20 for m in momentos):
            momentos.append({"inicio": round(max(0, a - 20), 1), "fim": round(min(total, b + 10), 1), "trecho": t,
                             "t": round(a, 1)})
    return {"momentos": momentos, "aviso": aviso}


def criar_da_pagina(video, inicio, fim, formato, palavras=None, origem="busca", zooms=None, montagem=None,
                    correcoes=None, extras=None):
    """Monta na hora um clipe pedido na página."""
    if not (inicio >= 0 and 3 <= fim - inicio <= 180):
        raise ValueError("O clipe precisa ter entre 3 e 180 segundos.")
    cfg, total = config(), duracao(video)
    marca = object()
    criando.add(marca)
    try:
        if palavras is None:
            try:
                palavras = ler_fala(video)
            except ValueError:
                palavras = ouvir(video, inicio, fim, cfg) if formato != "tela" and cfg["legendas"] else []
        criar_clipe(video, round(inicio, 1), palavras, cfg, total, (inicio, min(fim, total)), formato, origem,
                    zooms, montagem, correcoes, extras)
    finally:
        criando.discard(marca)


def clipar_agora(formato):
    video = listar_videos().get(aovivo["video"])
    if not video:
        raise ValueError("Nenhuma live em andamento agora.")
    cfg = config()
    fim = duracao(video) - 0.5
    inicio = max(0, fim - cfg["segundos_antes"])
    palavras = ouvir(video, inicio, fim, cfg) if formato != "tela" and cfg["legendas"] else []
    criar_da_pagina(video, inicio, fim, formato, palavras, "botao")


def previa(video, inicio, fim):
    """Trecho leve, só para assistir antes de criar o clipe."""
    tmp = DADOS / f"previa_{secrets.token_hex(4)}.mp4"
    try:
        rodar_ffmpeg(["-ss", f"{inicio:.2f}", "-t", f"{min(180, fim - inicio):.2f}", "-i", str(video),
                      "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale=854:-2,fps=30,format=yuv420p",
                      "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-c:a", "aac", "-b:a", "96k",
                      "-ac", "2", "-movflags", "+faststart", str(tmp)])
        return tmp.read_bytes()
    finally:
        tmp.unlink(missing_ok=True)


_duracoes = {}


def duracao_guardada(p):
    """Duração para a página. Não relê o arquivo a cada consulta."""
    tam = p.stat().st_size
    velha = _duracoes.get(p.name)
    if not velha or (velha[0] != tam and time.time() - velha[2] > 10):
        try:
            velha = (tam, duracao(p), time.time())
        except Exception:
            velha = (tam, 0, time.time())
        _duracoes[p.name] = velha
    return velha[1]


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
    aovivo.update(gravando=True, video=nome, erro="", texto="Live encontrada. Preparando o reconhecimento de voz.")
    palavras, feitos, conferidos, duvidas, pos = [], [], {}, [], 0.0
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
                for t in momentos_falados(video, palavras, cfg, conferidos, duvidas):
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
        mudar("videos", nome, situacao="pronto", encontrados=len(feitos), duvidas=duvidas[:60])
        aovivo.update(gravando=False, video="", texto="")
        if pos:      # com a live encerrada, escuta tudo de novo com calma
            enfileirar_video(nome)
            if config()["highlights"].get("auto"):
                pedir_kills(nome)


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

EXPLICACOES = {
    "unaudited_client_can_only_post_to_private_accounts":
        "seu aplicativo do TikTok ainda não passou pela auditoria. Até lá, sua conta precisa estar privada na hora de "
        "postar e a visibilidade precisa ser Somente eu. Use o rascunho ou o site do TikTok para postar em público.",
    "scope_not_authorized": "falta uma permissão. Desconecte e conecte a conta de novo, em Ajustes.",
    "access_token_invalid": "a conexão venceu. Conecte a conta de novo, em Ajustes.",
    "spam_risk_too_many_posts": "você chegou ao limite de postagens de hoje.",
    "spam_risk_too_many_pending_share": "há rascunhos demais esperando no aplicativo. Poste ou apague algum antes.",
    "spam_risk_user_banned_from_posting": "sua conta está impedida de postar agora.",
    "reached_active_user_cap": "seu aplicativo chegou ao limite de contas de hoje.",
    "privacy_level_option_mismatch": "essa visibilidade não está disponível para a sua conta.",
}


def resposta(r, servico):
    try:
        d = r.json()
    except ValueError:
        raise RuntimeError(f"{servico} respondeu com erro {r.status_code}")
    erro = d.get("error")
    if isinstance(erro, dict) and erro.get("code") not in (None, "ok"):
        raise RuntimeError(f"{servico}: {EXPLICACOES.get(erro['code']) or erro.get('message') or erro['code']}")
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
                                         "vence": time.time() + d["expires_in"] - 300,
                                         "escopos": d.get("scope", "")})
    return d["access_token"]


def acesso_tiktok():
    arq = DADOS / "tiktok_token.json"
    if not arq.exists():
        raise RuntimeError("Conecte sua conta do TikTok em Ajustes.")
    with trava:      # duas renovações ao mesmo tempo invalidariam uma à outra
        t = json.loads(arq.read_text(encoding="utf-8"))
        if time.time() < t["vence"]:
            return t["acesso"]
        return salvar_token_tiktok({"grant_type": "refresh_token", "refresh_token": t["renovacao"]})


def conta_tiktok():
    """Nome da conta e o que ela pode escolher ao postar. O TikTok pede essa consulta antes de cada postagem."""
    return resposta(requests.post(f"{TIKTOK}/post/publish/creator_info/query/", timeout=60, headers={
        "Authorization": f"Bearer {acesso_tiktok()}", "Content-Type": "application/json; charset=UTF-8"}),
        "TikTok")["data"]


_app_tiktok = {"acesso": "", "vence": 0}


def musicas_tiktok(genero, pais):
    """Músicas em alta da biblioteca comercial do TikTok, liberadas para postagens."""
    if time.time() > _app_tiktok["vence"]:
        c = credenciais()["tiktok"]
        d = resposta(requests.post(f"{TIKTOK}/oauth/token/", timeout=60, data={
            "client_key": c["client_key"], "client_secret": c["client_secret"],
            "grant_type": "client_credentials"}), "TikTok")
        _app_tiktok.update(acesso=d["access_token"], vence=time.time() + d["expires_in"] - 300)
    d = resposta(requests.get(f"{TIKTOK}/discovery/cml/trending_list/", timeout=60, headers={
        "Authorization": f"Bearer {_app_tiktok['acesso']}"},
        params={"genre": genero, "country_code": pais, "date_range": "7DAY"}), "TikTok")
    d = d.get("data", d)
    lista = d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), [])
    musicas = []
    for m in lista:
        trecho = m.get("trending_song_clip") or {}
        if str(trecho.get("song_clip_id", "-1")) in ("-1", ""):
            trecho = m.get("full_duration_song_clip") or {}
        if str(trecho.get("song_clip_id", "-1")) not in ("-1", ""):
            musicas.append({"id": str(trecho["song_clip_id"]), "ouvir": trecho.get("preview_url", ""),
                            "nome": m.get("commercial_music_name") or m.get("name") or "Sem nome",
                            "artista": m.get("artist") or ""})
    return musicas


def conferir_postagem(o, duracao_clipe):
    """Regras do TikTok para postagem direta, conferidas de novo antes de enviar."""
    conta = conta_tiktok()
    if o["privacidade"] not in conta["privacy_level_options"]:
        raise ValueError("Escolha quem pode ver o vídeo.")
    if o["conteudo_pago"] and o["privacidade"] == "SELF_ONLY":
        raise ValueError("Conteúdo pago por uma marca não pode ficar como Somente eu.")
    if duracao_clipe > conta.get("max_video_post_duration_sec", 600):
        raise ValueError(f"Sua conta só posta vídeos de até {conta['max_video_post_duration_sec']} segundos.")
    info = {"video_cover_timestamp_ms": int(o.get("capa_ms", 1000)), "title": o["titulo"][:2200], "privacy_level": o["privacidade"],
            "disable_comment": not o["comentarios"] or conta.get("comment_disabled", False),
            "disable_duet": not o["dueto"] or conta.get("duet_disabled", False),
            "disable_stitch": not o["costura"] or conta.get("stitch_disabled", False),
            "brand_content_toggle": bool(o["conteudo_pago"]), "brand_organic_toggle": bool(o["marca_propria"])}
    if o.get("musica"):
        info["music_sound_info"] = {"music_sound_id": str(o["musica"])}
    return info


def postar_tiktok(arquivo, opcoes):
    """Posta direto, ou manda como rascunho para terminar no aplicativo."""
    direto = opcoes["modo"] == "direto"
    auth = {"Authorization": f"Bearer {acesso_tiktok()}"}
    tamanho = arquivo.stat().st_size
    parte = tamanho if tamanho <= 64_000_000 else 10_000_000
    partes = tamanho // parte
    pedido = {"source_info": {"source": "FILE_UPLOAD", "video_size": tamanho, "chunk_size": parte,
                              "total_chunk_count": partes}}
    if direto:
        pedido["post_info"] = conferir_postagem(opcoes, duracao(arquivo))
    d = resposta(requests.post(f"{TIKTOK}/post/publish/{'' if direto else 'inbox/'}video/init/", headers=auth,
                               timeout=60, json=pedido), "TikTok")["data"]
    with arquivo.open("rb") as f:
        for i in range(partes):
            dados = f.read() if i == partes - 1 else f.read(parte)
            r = requests.put(d["upload_url"], data=dados, timeout=900, headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {i * parte}-{i * parte + len(dados) - 1}/{tamanho}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"TikTok não aceitou o envio (erro {r.status_code})")
    for _ in range(36):
        try:
            s = requests.post(f"{TIKTOK}/post/publish/status/fetch/", headers=auth, timeout=60,
                              json={"publish_id": d["publish_id"]}).json().get("data", {})
        except (requests.RequestException, ValueError):
            s = {}      # o vídeo já foi enviado: falhar aqui faria você postar duas vezes
        if s.get("status") == "PUBLISH_COMPLETE":
            return "Postado no TikTok"
        if s.get("status") == "SEND_TO_USER_INBOX":
            return "Rascunho no TikTok: abra a notificação no aplicativo para terminar"
        if s.get("status") == "FAILED":
            raise RuntimeError(f"TikTok recusou o vídeo: {s.get('fail_reason', '')}")
        time.sleep(5)
    return "Enviado ao TikTok, ainda em processamento. Confira no aplicativo antes de postar de novo"


def publicar_tiktok(chave, opcoes, voltar):
    """voltar é a situação do clipe antes do envio."""
    trabalho.update(texto="Enviando para o TikTok", progresso=0.5)
    opcoes = {**opcoes, "capa_ms": (estado()["clipes"][chave].get("abertura", 0) + 1) * 1000}
    try:
        envio = {"ok": True, "msg": postar_tiktok(CLIPES / f"{chave}.mp4", opcoes)}
    except Exception as e:
        traceback.print_exc()
        envio = {"ok": False, "msg": str(e)}
    with trava:
        envios = {**estado()["clipes"][chave]["envios"], "tiktok": envio}
        mudar("clipes", chave, envios=envios, situacao="aprovado" if envio["ok"] else voltar)


def separar_para_site(chave):
    """Deixa o vídeo pronto para arrastar para o site do TikTok."""
    c = estado()["clipes"][chave]
    alvo = APROVADOS / f"{nome_do_arquivo(chave, c)}.mp4"
    shutil.copy2(CLIPES / f"{chave}.mp4", alvo)
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{alvo}"')
    return {"arquivo": alvo.name}


def plataformas():
    c = credenciais()
    return {"instagram": bool(c["instagram"]["token"] and c["instagram"]["id_da_conta"]),
            "tiktok": (DADOS / "tiktok_token.json").exists(),
            "tiktok_direto": "video.publish" in ler(DADOS / "tiktok_token.json", {"escopos": ""})["escopos"],
            "tiktok_erro": Pagina.erro_login,
            "tiktok_configurado": bool(c["tiktok"]["client_key"] and c["tiktok"]["client_secret"])}


def nome_do_arquivo(chave, c):
    t = int(c["inicio"])
    sufixo = "_tela" if c.get("formato") == "tela" else ""
    nome = re.sub(r"[^\w-]+", "_", Path(c["video"]).stem)
    return f"{nome}_{t // 3600}h{t // 60 % 60:02}m{t % 60:02}s{sufixo}_{chave[:4]}"


def publicar(chave, destinos):
    c = estado()["clipes"][chave]
    arquivo = CLIPES / f"{chave}.mp4"
    base = nome_do_arquivo(chave, c)
    shutil.copy2(arquivo, APROVADOS / f"{base}.mp4")
    (APROVADOS / f"{base}.txt").write_text(c["legenda"], encoding="utf-8")
    envios = dict(c["envios"])
    for d in destinos:
        if envios.get(d, {}).get("ok"):      # nunca posta o mesmo clipe duas vezes
            continue
        trabalho.update(texto=f"Enviando para o {d.capitalize()}", progresso=0.5)
        try:
            msg = {"instagram": postar_instagram}[d](arquivo, c["legenda"])
            envios[d] = {"ok": True, "msg": msg}
        except Exception as e:
            envios[d] = {"ok": False, "msg": str(e)}
        mudar("clipes", chave, envios=envios)
    falhou = any(not envios.get(d, {}).get("ok") for d in destinos)
    mudar("clipes", chave, situacao="revisar" if falhou else "aprovado")


# ---------------------------------------------------------------- atualização pelo GitHub

PROTEGIDAS = {"dados", "gravacoes", "clipes", "aprovados", "musicas", "montagens", ".venv"}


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
    return aovivo["gravando"] or criando or trabalho["texto"] or not fila.empty() or any(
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
            i = subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(teste / req)], capture_output=True)
            if i.returncode:
                raise RuntimeError("Um componente não foi instalado: " + i.stderr.decode("utf-8", "replace")[-300:])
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
            {"processar": processar, "ajustar": ajustar, "publicar": publicar,
             "tiktok": publicar_tiktok,
             "kills": procurar_jogadas, "highlight": criar_highlight}[tipo](chave, *args)
        except Exception as e:
            traceback.print_exc()
            trabalho["erro"] = str(e)
            if tipo == "processar":
                mudar("videos", chave, situacao="erro")
            elif tipo not in ("kills", "highlight"):
                mudar("clipes", chave, situacao="revisar")
        trabalho.update(texto="", progresso=0)


def pedir_kills(nome):
    with trava:
        if estado()["videos"].get(nome, {}).get("kills_situacao") in ("fila", "fazendo") and (
                not fila.empty() or trabalho["texto"]):
            return
        atual = estado()["videos"].get(nome, {}).get("situacao", "antigo")
        mudar("videos", nome, situacao=atual, kills_situacao="fila")
    fila.put(("kills", nome, ()))


def enfileirar_video(nome, recuperar=False):
    with trava:
        if estado()["videos"].get(nome, {}).get("situacao") in ("fila", "aovivo"):
            return
        mudar("videos", nome, situacao="fila")
    fila.put(("processar", nome, (True, recuperar)))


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
    erro_login = ""

    def log_message(self, *_):
        pass

    def enviar(self, corpo, tipo="application/json", codigo=200, extra=None):
        if not isinstance(corpo, bytes):
            corpo = (corpo if isinstance(corpo, str) else json.dumps(corpo)).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo + ("; charset=utf-8" if "text" in tipo else ""))
        self.send_header("Content-Length", str(len(corpo)))
        if "Cache-Control" not in (extra or {}):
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
                videos = [{"nome": n, "duracao": duracao_guardada(p), **e["videos"].get(n, {"situacao": "novo"})}
                          for n, p in listar_videos().items()]
                clipes = sorted(({"id": k, **c} for k, c in e["clipes"].items()),
                                key=lambda c: -c["criado"])
                self.enviar({"config": config(), "videos": videos, "clipes": clipes, "trabalho": trabalho, "aovivo": aovivo,
                             "versao": versao, "ocupado": bool(ocupado()), "sessao": SESSAO,
                             "plataformas": plataformas()})
            elif u.path == "/quadro":
                video = listar_videos()[q["video"]]
                t = float(q["t"]) if "t" in q else duracao(video) * min(0.99, max(0, float(q.get("pos", 0.5))))
                self.enviar(rodar_ffmpeg(["-ss", str(t), "-i", str(video), "-frames:v", "1", "-vf", f"scale={640 if 't' in q else 1280}:-2",
                                          "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"]), "image/jpeg",
                            extra={"Cache-Control": "private, max-age=86400"})
            elif m := re.fullmatch(r"/clipe/([0-9a-f]{12})\.mp4", u.path):
                nome = nome_do_arquivo(m[1], estado()["clipes"][m[1]]) if "baixar" in q else None
                self.enviar_video(CLIPES / f"{m[1]}.mp4", nome)
            elif m := re.fullmatch(r"/editor/([0-9a-f]{16})\.(mp4|jpg)", u.path):
                self.enviar_video(DADOS / f"editor_{m[1]}.{m[2]}", tipo="video/mp4" if m[2] == "mp4" else "image/jpeg")
            elif u.path == "/musica":
                arq = MUSICAS / Path(q["nome"]).name
                if arq.suffix.lower() not in TIPOS_DE_SOM:
                    raise ValueError("Não é um som.")
                self.enviar_video(arq, tipo=mimetypes.guess_type(arq.name)[0] or "audio/mpeg")
            elif u.path == "/tela":
                campos = {k: q.get(k, "") for k in ("texto_cima", "texto_canal", "texto_baixo")}
                self.enviar(tela_de_exemplo({**config(), **campos}, q.get("formato", "vertical")), "image/jpeg")
            elif u.path == "/previa":
                self.enviar(previa(gravacao(q["video"]), float(q["inicio"]), float(q["fim"])), "video/mp4")
            elif m := re.fullmatch(r"/capa/([0-9a-f]{12})\.jpg", u.path):
                abertura = estado()["clipes"].get(m[1], {}).get("abertura", 0)
                self.enviar(rodar_ffmpeg(["-ss", str(abertura + 1), "-i", str(CLIPES / f"{m[1]}.mp4"), "-frames:v", "1",
                                          "-vf", "scale=540:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5",
                                          "-"]), "image/jpeg")
            elif u.path == "/tiktok/login":
                verif, est = secrets.token_hex(32), secrets.token_hex(16)
                Pagina.pkce = {"verificador": verif, "estado": est}
                self.enviar("", codigo=302, extra={"Location": "https://www.tiktok.com/v2/auth/authorize/?" +
                            urllib.parse.urlencode({
                                "client_key": credenciais()["tiktok"]["client_key"], "response_type": "code",
                                "scope": "user.info.basic,video.upload,video.publish", "redirect_uri": REDIRECT, "state": est,
                                "code_challenge": hashlib.sha256(verif.encode()).hexdigest(),
                                "code_challenge_method": "S256"})})
            elif u.path == "/tiktok/callback":
                esperado, verif = Pagina.pkce.get("estado"), Pagina.pkce.get("verificador")
                Pagina.pkce, Pagina.erro_login = {}, ""
                try:
                    if not esperado or q.get("state") != esperado or "code" not in q:
                        raise RuntimeError(q.get("error_description") or q.get("error") or "Tente conectar de novo.")
                    salvar_token_tiktok({"grant_type": "authorization_code", "code": q["code"],
                                         "redirect_uri": REDIRECT, "code_verifier": verif})
                except Exception as e:
                    Pagina.erro_login = f"O login do TikTok não foi concluído. {e}"
                self.enviar("", codigo=302, extra={"Location": "/#ajustes"})
            elif u.path == "/assistir":
                self.transmitir(listar_videos()[q["video"]], max(0, float(q.get("t", 0))))
            else:
                self.enviar({"erro": "Não encontrado"}, codigo=404)
        except (BrokenPipeError, ConnectionError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.enviar({"erro": str(e)}, codigo=500)

    def transmitir(self, video, t):
        """Toca a gravação a partir de t. A imagem vai como está; o som é refeito, porque o das gravações da Kick
        (.ts) não cabe direto no mp4 e sairia mudo."""
        self.close_connection = True
        ff = subprocess.Popen([FFMPEG, "-hide_banner", "-loglevel", "quiet", "-ss", f"{t:.2f}", "-i", str(video),
                               "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ac", "2",
                               "-af", "aresample=48000:async=1", "-avoid_negative_ts", "make_zero",
                               "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, creationflags=BAIXA_PRIORIDADE)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            while dados := ff.stdout.read(1 << 16):
                self.wfile.write(dados)
        finally:      # o navegador trocou de ponto ou fechou a página
            ff.kill()
            ff.stdout.close()
            ff.wait()

    def enviar_video(self, arquivo, baixar_como=None, tipo="video/mp4"):
        tamanho = arquivo.stat().st_size
        m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        a = int(m[1]) if m else 0
        b = min(int(m[2]) if m and m[2] else tamanho - 1, tamanho - 1)
        if a > b:
            return self.enviar("", codigo=416, extra={"Content-Range": f"bytes */{tamanho}"})
        self.send_response(206 if m else 200)
        self.send_header("Content-Type", tipo)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(b - a + 1))
        if baixar_como:
            nome = urllib.parse.quote(baixar_como + ".mp4")
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{nome}")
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
        u = urllib.parse.urlparse(self.path)
        if u.path == "/musica" and self.local() and self.headers.get("Content-Type") == "application/octet-stream":
            try:
                nome = urllib.parse.parse_qs(u.query)["nome"][0]
                return self.enviar({**guardar_musica(nome, self.rfile, int(self.headers.get("Content-Length", 0))),
                                    "musicas": musicas()})
            except Exception as e:
                self.close_connection = True
                return self.enviar({"erro": str(e)}, codigo=400)
        if not self.local() or self.headers.get("Content-Type") != "application/json":
            self.close_connection = True
            return self.enviar({"erro": "Acesso negado"}, codigo=403)
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.enviar(self.acao(self.path, d) or {"ok": True})
        except Exception as e:
            self.enviar({"erro": str(e)}, codigo=400)

    def acao(self, rota, d):
        if rota == "/api/config":
            novo = {k: v for k, v in d.items() if k in CONFIG_PADRAO}
            if "pasta_videos" in novo and not Path(novo["pasta_videos"]).is_dir():
                raise ValueError("Essa pasta não existe. Copie o caminho completo dela.")
            if "highlights" in novo:
                padrao, h = CONFIG_PADRAO["highlights"], novo["highlights"]
                h = {k: type(v)(h.get(k, v)) for k, v in {**padrao, **config()["highlights"]}.items() if k in padrao}
                faixa = {"antes": (1, 20), "depois": (0.5, 10), "juntar": (1, 60), "minimo": (1, 5), "max_tiros": (0, 99)}
                for k, (a, b) in faixa.items():
                    h[k] = min(b, max(a, h[k]))
                if h["formato"] not in ("jogo", "vertical", "tela"):
                    raise ValueError("Formato desconhecido")
                novo["highlights"] = h
            if "canal" in novo:
                novo["canal"] = novo["canal"].strip().rstrip("/").rsplit("/", 1)[-1].lstrip("@").lower()
                if not re.fullmatch(r"[a-z0-9_-]*", novo["canal"]):
                    raise ValueError("Escreva só o nome do canal, como aparece no endereço kick.com/nome.")
            if novo.get("formato", "ambos") not in ("vertical", "tela", "ambos"):
                raise ValueError("Formato desconhecido")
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
        if rota == "/api/excluir":
            return excluir_de_vez(d["ids"])
        if rota == "/api/kills_fora":      # lixeira das jogadas; vale mesmo se procurar de novo
            with trava:
                v = estado()["videos"].get(d["video"])
                if not v:
                    raise ValueError("Essa gravação não está mais na lista.")
                fora, excluidas = set(v.get("kills_fora", [])), set(v.get("kills_excluidas", []))
                mexer = {round(float(t), 1) for t in d["kills"]}
                if d["acao"] == "descartar":
                    fora |= mexer
                else:
                    fora = {t for t in fora if all(abs(t - m) > 0.6 for m in mexer)}
                    if d["acao"] == "excluir":
                        excluidas |= mexer
                mudar("videos", d["video"], kills_fora=sorted(fora), kills_excluidas=sorted(excluidas))
            return
        if rota in ("/api/kills", "/api/highlight"):
            v = estado()["videos"].get(d["video"], {})
            if d["video"] not in listar_videos():
                raise ValueError("Essa gravação não está mais na pasta.")
            if v.get("situacao") in ("aovivo", "baixando"):
                raise ValueError("Espere a live ou o download terminar para procurar jogadas.")
            if rota == "/api/kills":
                return pedir_kills(d["video"])
            tem = {k["t"] for k in v.get("kills", [])}
            lista = [[float(t) for t in j] for j in d["jogadas"] if j]
            if not lista or any(t not in tem for j in lista for t in j):
                raise ValueError("Escolha pelo menos uma jogada.")
            for parte in ([lista] if d.get("juntar") else [[j] for j in lista]):
                fila.put(("highlight", d["video"], (parte,)))
            return
        if rota == "/api/processar":
            if d["video"] not in listar_videos():
                raise ValueError("Vídeo não encontrado")
            return enfileirar_video(d["video"], True)
        if rota == "/api/baixar":
            m = re.match(r"https?://(?:www\.)?kick\.com/([\w-]+)/videos/([\w-]+)", d["link"].strip())
            if not m:
                raise ValueError("Cole o link de um vídeo, no formato kick.com/canal/videos/...")
            threading.Thread(target=baixar_gravacao, args=(f"https://kick.com/{m[1]}/videos/{m[2]}",),
                             daemon=True).start()
            return
        if rota == "/api/tiktok_chaves":
            chaves = {k: str(d[k]).strip() for k in ("client_key", "client_secret")}
            if not all(chaves.values()):
                raise ValueError("Preencha a Client key e a Client secret.")
            with trava:
                gravar(RAIZ / "credenciais.json", {**credenciais(), "tiktok": chaves})
                (DADOS / "tiktok_token.json").unlink(missing_ok=True)
            _app_tiktok["vence"], Pagina.erro_login = 0, ""
            return
        if rota == "/api/tiktok_sair":
            c, arq = credenciais()["tiktok"], DADOS / "tiktok_token.json"
            if arq.exists():
                acesso = json.loads(arq.read_text(encoding="utf-8"))["acesso"]
                arq.unlink()
                try:
                    requests.post(f"{TIKTOK}/oauth/revoke/", data={**c, "token": acesso}, timeout=20)
                except requests.RequestException:
                    pass
            return
        if rota == "/api/tiktok_conta":
            return conta_tiktok()
        if rota == "/api/tiktok_musicas":
            return {"musicas": musicas_tiktok(d["genero"], d["pais"])}
        if rota in ("/api/buscar", "/api/clipar"):
            video = listar_videos().get(d["video"])
            if not video:
                raise ValueError("Essa gravação não está mais na pasta.")
            if rota == "/api/buscar":
                return buscar_cena(video, d["texto"])
            return criar_da_pagina(video, float(d["inicio"]), float(d["fim"]), d["formato"])
        if rota == "/api/clipar_agora":
            return clipar_agora(d["formato"])
        if rota in ("/api/descartar_todos", "/api/recuperar_todos"):
            de, para = ("revisar", "descartado") if rota == "/api/descartar_todos" else ("descartado", "revisar")
            with trava:
                e, quantos = estado(), 0
                for k in d["ids"]:      # só os que estavam na tela: um clipe que acabou de chegar não some junto
                    if e["clipes"].get(k, {}).get("situacao") == de:
                        e["clipes"][k]["situacao"] = para
                        quantos += 1
                gravar(DADOS / "estado.json", e)
            return {"quantos": quantos}
        if rota == "/api/aplicar_layout":
            videos, quantos = listar_videos(), 0
            with trava:
                for k, c in estado()["clipes"].items():
                    if c["situacao"] == "revisar" and c["video"] in videos and c.get("origem") != "highlight":
                        mudar("clipes", k, situacao="ocupado")
                        fila.put(("ajustar", k, (c["inicio"], c["fim"], None)))
                        quantos += 1
            return {"quantos": quantos}
        if rota == "/api/musicas":
            return {"musicas": musicas()}
        if rota == "/api/apagar_musica":
            arq = MUSICAS / Path(str(d["arquivo"])).name
            if arq.suffix.lower() in TIPOS_DE_SOM:
                arq.unlink(missing_ok=True)
            return {"musicas": musicas()}
        chave = d["id"]
        if rota == "/api/edicao":
            return edicao(chave)
        if rota == "/api/outro_formato":
            c = estado()["clipes"][chave]
            video = gravacao(c["video"])
            if not video:
                raise ValueError("A gravação original não está mais na pasta.")
            outro = "vertical" if c.get("formato") == "tela" else "tela"
            m = c.get("montagem")
            if m:      # o estilo da legenda e o enquadramento são de cada formato
                m = conferir_montagem({**m, "legenda": None, "quadro": ""}, c["inicio"], c["fim"], outro, config())
            dele = {k: c[k] for k in ("titulo", "live", "kills") if k in c}
            return criar_da_pagina(video, c["inicio"], c["fim"], outro, montagem=m, extras=dele,
                                   origem="highlight" if c.get("origem") == "highlight" else "busca", correcoes=c.get("correcoes"),
                                   zooms=c["zooms"] if c.get("zoom_manual") else None)
        with trava:
            c = estado()["clipes"][chave]
            if rota == "/api/recuperar":
                if c["situacao"] == "descartado":
                    mudar("clipes", chave, situacao="revisar")
                return
            if rota in ("/api/tiktok", "/api/tiktok_site", "/api/texto"):
                if c["situacao"] not in ("revisar", "aprovado"):
                    raise ValueError("Este clipe está sendo processado.")
                mudar("clipes", chave, legenda=d["titulo"])
                if rota == "/api/texto":
                    return
                if rota == "/api/tiktok_site":
                    return separar_para_site(chave)
                if c["envios"].get("tiktok", {}).get("ok"):
                    raise ValueError("Este clipe já foi enviado ao TikTok.")
                if d["modo"] not in ("direto", "rascunho"):
                    raise ValueError("Escolha como enviar.")
                mudar("clipes", chave, situacao="ocupado")
                fila.put(("tiktok", chave, (d, c["situacao"])))
                return
            if c["situacao"] != "revisar":
                raise ValueError("Este clipe já está sendo processado ou já foi aprovado.")
            if rota == "/api/ajustar":
                a, b = float(d["inicio"]), float(d["fim"])
                video = gravacao(c["video"])
                total = duracao(video) if video else c["total"]      # ao vivo, a gravação continua crescendo
                if not (0 <= a < b <= total + 1 and 3 <= b - a <= 180):
                    raise ValueError("O clipe precisa ter entre 3 e 180 segundos, dentro da gravação.")
                montagem = conferir_montagem(d["montagem"], a, b, c.get("formato"), config()) if d.get("montagem") else None
                if montagem and no_clipe(b, montagem["partes"]) < 2:
                    raise ValueError("O clipe precisa ter pelo menos 2 segundos.")
                mudar("clipes", chave, situacao="ocupado", legenda=d["legenda"])
                correcoes, zooms = d.get("correcoes"), d.get("zooms")
                if correcoes is not None:
                    correcoes = {str(k)[:12]: str(v)[:60] for k, v in correcoes.items()}
                if zooms is not None:
                    zooms = sorted([round(float(x), 2), round(float(y), 2)] for x, y in zooms if a <= x < y <= b)[:20]
                fila.put(("ajustar", chave, (a, b, d.get("telas"), zooms, correcoes, montagem)))
            elif rota == "/api/aprovar":
                prontas = plataformas()
                destinos = [x for x in d["destinos"] if x == "instagram" and prontas[x]
                            and c.get("formato") != "tela"]
                mudar("clipes", chave, situacao="ocupado", legenda=d["legenda"])
                fila.put(("publicar", chave, (destinos,)))
            elif rota == "/api/confirmar":
                mudar("clipes", chave, origem="voz")
            elif rota == "/api/descartar":
                mudar("clipes", chave, situacao="descartado")
            else:
                raise ValueError("Ação desconhecida")


def main():
    for p in (DADOS, CLIPES, APROVADOS, MUSICAS, MONTAGENS, RAIZ / "gravacoes"):
        p.mkdir(exist_ok=True)
    for nome, padrao in (("config.json", CONFIG_PADRAO), ("credenciais.json", CREDENCIAIS_PADRAO)):
        if not (RAIZ / nome).exists():
            gravar(RAIZ / nome, padrao)
    salvo = json.loads((RAIZ / "config.json").read_text(encoding="utf-8"))
    if salvo.get("gatilhos_novos") != 2:      # palavras pedidas em dezembro de 2026
        if not salvo.get("gatilhos_novos") or salvo.get("gatilhos") == ["clipa", "clipe", "alguém clipa"]:
            salvo["gatilhos"] = CONFIG_PADRAO["gatilhos"]
        salvo["gatilhos_novos"] = 2
        gravar(RAIZ / "config.json", salvo)
    if "canal" not in salvo:      # veio da primeira versão
        for k in ("modelo", "gpu"):
            salvo.pop(k, None)
        salvo["webcam"] = salvo.get("webcam") or CONFIG_PADRAO["webcam"]
        gravar(RAIZ / "config.json", {**CONFIG_PADRAO, **salvo})
    with trava:      # o que ficou pela metade quando o programa foi fechado volta a ficar disponível
        e = estado()
        for v in e["videos"].values():
            v["situacao"] = "antigo" if v["situacao"] in ("fila", "aovivo", "baixando") else v["situacao"]
            if v.get("kills_situacao") in ("fila", "fazendo"):
                v["kills_situacao"] = ""
        for c in e["clipes"].values():
            c["situacao"] = "revisar" if c["situacao"] == "ocupado" else c["situacao"]
        gravar(DADOS / "estado.json", e)
    servidor = ThreadingHTTPServer(("127.0.0.1", PORTA), Pagina)
    threading.Thread(target=trabalhador, daemon=True).start()
    threading.Thread(target=vigiar_pasta, daemon=True).start()
    threading.Thread(target=vigiar_live, daemon=True).start()
    threading.Thread(target=vigiar_versao, daemon=True).start()
    print(f"Clipador Marte08 aberto em http://127.0.0.1:{PORTA}  (feche esta janela para encerrar)")
    if not os.environ.get("CLIPADOR_REINICIO"):
        webbrowser.open(f"http://127.0.0.1:{PORTA}")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    if "--verificar" in sys.argv:      # a atualização usa isto para testar a versão nova
        import faster_whisper  # noqa: F401
        import jogadas  # noqa: F401
        import streamlink  # noqa: F401
        sys.exit(0)
    main()
