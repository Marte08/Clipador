"""Acha as suas kills no Valorant lendo o canto superior direito da tela, onde o jogo mostra quem matou quem.

Calibrado com imagens da própria live: a linha das suas kills tem o retrato com fundo amarelo à esquerda, seguido do
verde do time e do vermelho do adversário. A mira branca antes da divisão das cores é o headshot."""
import base64

# a tela é reduzida para LARGURA x ALTURA; o recorte das kills começa em (X0, Y0)
LARGURA, ALTURA, X0, Y0, REC_L, REC_A = 1976, 1110, 1464, 60, 512, 240
PRIMEIRA, PASSO, ALTO = 39, 40, 36      # posição das linhas dentro do recorte
MIRA = (
    "EhIREBAQEBESERISEhESEhMTFBQTExMTEhQWGBoZGBcYGRscHh0dHRsaGhoaGxscHBwcHB0fICAgICAgHx4eICMnKSknJSUmKCsvLSwsKikoKC"
    "goKCgoKCgpKiwtLi4vMC8uLSwvNDg6NzU0NDU3Oz07IyMiIR8cGxsbGhgYFxgZGRsdHiAhISAeHCQwNTMrKCUnKCotLy0XFBQUEQwKCQgHBQQD"
    "AwQEBQgJDQ8QEA0KGC82LB4XFBYXGBocGBIREhQQCwgHBQQCAQAAAAACBAYICgsMCgonVF1DJRYNDg0OERQSEBATFRAMCAYEBAEAAAABAAIEBg"
    "gJCAcJDTl+i2AxGgwJCAgLDxAmIyIiHBQPDQsKCAcGBggJCg0PEhccIB0bTaKxekAsIh8bFhMSE0ZAOjQrIRkWFBIRDw8PERMVGRseLEJSPi5g"
    "usmMTkJGQjouIRgZenFiUT8uIR4bGxkXFhYYGh0hJzFKdpFkPmvH1phZWGtxak80IB/Eupp1UzYlIh8eHBoZGBkcICU2UHu10n8/acfXm11nia"
    "mtglMwKP/1x5JjPCYjICAeHBoZGRwiKU5/tuPwjkBnx9iaXW2Wy+PBf0k04NmxhFo4JSMhIB8dGhkZGyxAdrLb2cR5PWO9zpNVWXSt29qodkyv"
    "qo5xUDQkIyEhIB0bGRgcPWal3+28iF05Xq68iFFFSH694s+raXRxYVI/LCEgHx8fHBscHiVHcZzCw5RnTjZPh5FtRjs2XI6ys6NtPjw5Ni8lHh"
    "4dHR0aGh8pNlNxgo6LdF1JMz1aX005NjZKZHmDhWkdHiEkIh4bGxscGxkZJDtWcIaKiYaEeVY3LzQ1Mi86S2F0fYWJfBcXGRwbGBcXFxgXFRUl"
    "S3ygury5t7OjbD4sJSQoLEdrkKu2u7+1ERISFBQUFBQUFBMSEiVVlcLk5eDe18J8QiogHiIrU4Sw0t/k6eATExQVFRUVFRUVFRUWIT1heo6Qj4"
    "6Lf1k5KiQiIyc/W3SHkZWYkBUVFRUWFhUWFhUWFxkdJS44P0RISEVANi0qKyknJSsxOUFHS01IFxcXGBcWFRUVFRUXGRocICgvQFVcVkw6LDlN"
    "Tj4wMjVDVFpTSTsZGxweGhYUFBUUFBYYGBgaJTBbjqeWfFExTYOLZEBEUXegqohjQxscHyEcFhMTExMTFBUUFBYhLWaq1cuybjlerLuESlVzqt"
    "vbo2pEHR4fIBsVEhISEhIUFBQUFBogSoO40tOBQma7yo5RZZTA2b6CSzYhICAgGhQREREREhMUExMRExUvU4O61IVFacDPk1duoLq4j1owJx4d"
    "HiAaFBEQEBARERISERESFCAxTXyXYjdjvtCXWGKBi39aOiIgGxkdHxoTERAPEBAQEBAPDxARFBkkQlQ6KmHA1ZtaUFdVRzEiGRwXFhofGRMQDw"
    "0ODw8ODg4ODg4PERYkLSMfVq/Bi1A+ODQsIhkVGBUUGR4aFBEPDQ4PDQwMDQ4NDg8PEhUXFxpJlKFzQy8lJSIeGBQTFRUaHxsXFBIQEBEPDg4Q"
    "EBESEhMTEhEUGTxxeVg4KSAgIB4aFxUeHyEkIR4cGxoaGRgXGBgYGBobGxwbGhwfMU1RQDAqJiYlJCEfHigpKiopJyYmJiUkIiIjIyEhJCUnKC"
    "koKSkrMDEuLCwuLSwrKyoqJygoKSgmJiYmJSMhIiIjISElJicpKikpKCkqKyoqKy0sLCsqKSgrLC0tLCsrKysqKCcnKCgnKSwsLjAxMDAvMC8w"
    "MDAwMTExMTEwLystLi4vLy8uLS0rKSopKSorKy0uMDAwLy4uLy8vLy8wMTIxMC8t")


def _cores(a):
    import numpy as np
    a = a.astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    vermelho = (r > 140) & (r - g > 60) & (r - b > 50)
    verde = (g > 100) & (g - r > 30) & (b - r > 8) & (g - b < 75)
    amarelo = (r > 140) & (g > 140) & (np.minimum(r, g) - b > 55) & (abs(r - g) < 60)
    return vermelho, verde, amarelo


def _parecidos(p, q):
    import numpy as np
    p, q = p - p.mean(), q - q.mean()
    return float((p * q).sum() / np.sqrt((p * p).sum() * (q * q).sum() + 1e-6))


_mira = None


def minhas_linhas(a):
    """Kills suas visíveis no recorte: [(divisão das cores, nota do headshot, assinatura da vítima)]."""
    import numpy as np
    global _mira
    if _mira is None:
        _mira = np.frombuffer(base64.b64decode(MIRA), np.uint8).reshape(ALTO, 38).astype(np.float32)
    vermelho, verde, amarelo = _cores(a)
    achadas = []
    for n in range(5):
        y = PRIMEIRA + PASSO * n
        # fundo da linha, longe do texto: uma beirada em cima e outra embaixo
        beiradas = np.r_[y + 2:y + 6, y + ALTO - 6:y + ALTO - 2]
        cv = np.r_[0, np.cumsum(verde[beiradas].mean(0))]
        cr = np.r_[0, np.cumsum(vermelho[beiradas].mean(0))]
        xs = np.arange(230, 450)
        notas = np.minimum((cv[xs - 4] - cv[xs - 64]) / 60, (cr[xs + 44] - cr[xs + 4]) / 40)
        x = int(xs[notas.argmax()])
        if notas.max() < 0.6:
            continue
        meu = amarelo[y + 1:y + ALTO - 1]
        soma = np.convolve(meu.sum(0)[:x - 70], np.ones(46), "valid")
        j = int(soma.argmax())
        # na assistência o retrato amarelo é menor, e quem matou foi outro
        if soma[j] < 250 or (meu[:, j:j + 46].sum(1) >= 2).sum() < 26:
            continue
        branco = a[y:y + ALTO].min(2).astype(np.float32)
        mira = max(_parecidos(branco[:, x - 46 + d:x - 8 + d], _mira) for d in range(-6, 7))
        vitima = a[y:y + ALTO, x + 6:x + 62].mean(2)
        achadas.append((x, mira, vitima[:36, :56].reshape(9, 4, 14, 4).mean((1, 3))))
    return achadas


def _mesma(k, x, vitima):
    return abs(k["x"] - x) <= 4 and _parecidos(k["vitima"], vitima) > 0.6


def _tiros(quadros):
    """Conta quantas vezes o número de balas mudou na rajada que terminou na kill. É uma estimativa."""
    atual, espera, trocas = None, None, []
    for i, q in enumerate(quadros):
        m = q.min(2) > 195
        if not 25 < m.sum() < 900:      # faca na mão, clarão ou número sumido
            continue

        def igual(p):
            return p is not None and (m & p).sum() / max(1, (m | p).sum()) > 0.8
        if igual(atual):
            espera = None
        elif igual(espera) or atual is None:
            if atual is not None:
                trocas.append(i)
            atual, espera = m, None
        else:
            espera = m
    n, depois = 0, len(quadros)
    for i in reversed(trocas):      # só a última rajada: uma pausa de 1 s separa as rajadas
        if depois - i > 30:
            break
        n, depois = n + 1, i
    return n or None


def procurar(video, avisar=lambda p: None):
    """[{"t": segundos, "hs": bool, "tiros": int ou None}] de todas as suas kills na gravação."""
    import av
    import numpy as np
    ativas, kills = [], []

    def recorte(q, x=X0, y=Y0, larg=REC_L, alt=REC_A):
        a = q.reformat(width=LARGURA, height=ALTURA, format="rgb24").to_ndarray()
        return a[y:y + alt, x:x + larg]

    def quadros(c, de, ate, passo):
        """(instante, quadro) entre de e ate. Lê pelo relógio da gravação, igual ao corte do clipe."""
        s, comeco = c.streams.video[0], (c.start_time or 0) / 1e6
        c.seek(int((max(0, de - 5) + comeco) * 1e6))
        proximo = de
        for q in c.decode(s):
            t = (q.time or 0) - comeco
            if t > ate:
                break
            if t >= proximo - 0.002:
                proximo = max(proximo + passo, t + passo / 2)
                yield t, q

    with av.open(str(video)) as c:
        s = c.streams.video[0]
        inicio, total = (c.start_time or 0) / 1e6, (c.duration or 0) / 1e6
        s.thread_type = "AUTO"
        # as kills ficam uns 6 s na tela: bastam os quadros-chave, que são muito mais rápidos de ler
        s.codec_context.skip_frame = "NONKEY"
        chaves = []
        for q in c.decode(s):
            chaves.append(q.time)
            if len(chaves) >= 12:
                break
        espacos = sorted(b - a for a, b in zip(chaves, chaves[1:])) or [99]
        if espacos[-1] > 4:
            s.codec_context.skip_frame = "NONREF"
        c.seek(0)
        antes = -9
        for q in c.decode(s):
            if q.time is None:
                continue
            t = q.time - inicio
            if t - antes < 0.9:
                continue
            anterior, antes = antes, t
            avisar(min(0.85, t / max(1, total) * 0.85))
            ativas = [k for k in ativas if t - k["visto"] < 9]
            for x, mira, vitima in minhas_linhas(recorte(q)):
                for k in ativas:
                    if _mesma(k, x, vitima):
                        k["visto"] = t
                        k["miras"].append(mira)
                        break
                else:
                    k = {"x": x, "vitima": vitima, "visto": t, "t": t, "antes": max(0, anterior), "miras": [mira]}
                    ativas.append(k)
                    kills.append(k)
    prontas = []
    with av.open(str(video)) as c:
        c.streams.video[0].thread_type = "AUTO"
        for n, k in enumerate(kills):      # acha o instante exato e confirma o headshot em vários quadros
            avisar(0.85 + 0.15 * n / len(kills))
            certas = [(t, m) for t, q in quadros(c, max(0, k["antes"] - 0.2), k["t"] + 1, 0.1)
                      for x, m, v in minhas_linhas(recorte(q)) if _mesma(k, x, v)]
            if len(certas) < 3:      # sumiu ao olhar de perto: era engano
                continue
            t = certas[0][0]
            balas = [recorte(q, 1290, 1034, 92, 50) for _, q in quadros(c, max(0, t - 3), t + 0.1, 1 / 30)]
            prontas.append({"t": round(t, 1), "hs": float(np.median([m for _, m in certas] + k["miras"])) >= 0.62,
                            "tiros": _tiros(balas)})
    return sorted(prontas, key=lambda k: k["t"])
