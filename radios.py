#!/usr/bin/env python3
"""Faz o radios.json (rádios em direto) a partir do radios-fonte.txt.

Cada endereço é ouvido por uns segundos, sempre por HTTPS:
- com som: entra;
- sem som, mas numa porta fora do comum (muitas redes bloqueiam-nas): entra
  se o diretório público radio-browser.info o ouviu na última verificação;
- sem som: fica de fora e aparece na lista do fim.

Uso: python3 radios.py            escreve o radios.json
     python3 radios.py --testar   só testa, não escreve
Precisa apenas de Python 3 e do comando curl.
"""
import concurrent.futures
import datetime
import json
import re
import subprocess
import sys
import unicodedata
import urllib.parse

AGENTE = "Rubrica/1.0 (verificador do catalogo)"
DIRETORIO = ("https://de1.api.radio-browser.info/json/stations/"
             "bycountrycodeexact/PT?hidebroken=true&limit=3000")
MINIMO = 5000  # bytes de som para contar como emissão
ATALHOS = {
    "c": "https://centova.radio.com.pt/proxy/{}?mp=/stream",
    "r": "https://sp0.redeaudio.com/{}/stream",
    "j": "https://radios.justweb.pt/{}/stream",
    "j2": "https://radios2.justweb.pt/{}/stream",
    "j3": "https://radios3.justweb.pt/{}/stream",
    "s": "https://audio.serv.pt/{}",
    "z": "https://stream.zeno.fm/{}",
    "t": "https://playerservices.streamtheworld.com/api/"
         "livestream-redirect/{}.aac",
    "b": "https://stream-icy.bauermedia.pt/{}.aac",
    "y": "https://stream-icy.rayo.pt/{}.aac",
    "rtp": "https://radiocast.rtp.pt/{}.mp3",
    "p": "https://rs2.ptservidor.com/proxy/{}?mp=/stream",
}


def endereco(texto):
    atalho, _, resto = texto.partition(":")
    return ATALHOS[atalho].format(resto) if atalho in ATALHOS else texto


def identificador(nome):
    sem = unicodedata.normalize("NFD", nome.lower())
    sem = "".join(c for c in sem if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", sem).strip("-")


def ler(caminho):
    grupos = []
    for n, linha in enumerate(open(caminho, encoding="utf-8"), 1):
        linha = linha.strip()
        if not linha or linha.startswith("#"):
            continue
        titulo = re.fullmatch(r"\[([a-z]+)\] (.+)", linha)
        if titulo:
            grupos.append({"id": titulo[1], "nome": titulo[2], "radios": []})
            continue
        nome, local, onde = (p.strip() for p in linha.split("|", 2))
        radio = {"id": identificador(nome), "nome": nome}
        if local:
            radio["local"] = local
        radio["audio"] = endereco(onde)
        if not radio["audio"].startswith("https://"):
            sys.exit(f"linha {n}: o endereço tem de ser https")
        grupos[-1]["radios"].append(radio)
    for campo in ("id", "audio"):
        vistos = set()
        for r in (r for g in grupos for r in g["radios"]):
            if r[campo] in vistos:
                sys.exit(f"{campo} repetido: {r[campo]}")
            vistos.add(r[campo])
    return grupos


def pedir(url, limite=8):
    cmd = ["curl", "-sSL", "--proto", "=https", "--proto-redir", "=https",
           "-m", str(limite), "-A", AGENTE, "-D", "/dev/stderr",
           "-r", "0-30000", url]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=limite + 4)
    except subprocess.TimeoutExpired:
        return b"", ""
    return r.stdout, r.stderr.decode(errors="ignore")


def ouvir(url):
    """Devolve (há som, nome que o servidor dá à emissão)."""
    corpo, cabecalho = pedir(url)
    for _ in range(3):  # HLS: da lista para o pedaço de som mais recente
        if not corpo.lstrip().startswith(b"#EXTM3U"):
            break
        linhas = [s.strip() for s in corpo.decode(errors="ignore").splitlines()
                  if s.strip() and not s.startswith("#")]
        if not linhas:
            break
        url = urllib.parse.urljoin(url, linhas[-1])
        corpo, _ = pedir(url)
    nome = tipo = ""
    for linha in cabecalho.splitlines():
        chave, _, valor = linha.partition(":")
        if chave.lower() == "icy-name":
            nome = valor.strip()
        elif chave.lower() == "content-type":
            tipo = valor.strip()
    return len(corpo) > MINIMO and "html" not in tipo, nome


def no_diretorio():
    """Servidor e porta das emissões que o radio-browser ouviu há pouco."""
    try:
        lista = json.loads(pedir_tudo(DIRETORIO))
    except ValueError:
        return set()
    return {urllib.parse.urlsplit(r.get("url_resolved") or r["url"]).netloc
            for r in lista if r.get("lastcheckok")}


def pedir_tudo(url):
    return subprocess.run(["curl", "-sSL", "--proto", "=https", "-m", "40",
                           "-A", AGENTE, url], capture_output=True).stdout


def main():
    grupos = ler("radios-fonte.txt")
    todas = [r for g in grupos for r in g["radios"]]
    with concurrent.futures.ThreadPoolExecutor(50) as fila:
        ouvidas = dict(zip((r["id"] for r in todas),
                           fila.map(lambda r: ouvir(r["audio"]), todas)))
    # Uma falha pode ser só de momento: mais duas voltas, com menos pedidos
    # ao mesmo tempo (as portas fora do comum não se repetem).
    with concurrent.futures.ThreadPoolExecutor(10) as fila:
        for _ in range(2):
            outra = [r for r in todas if not ouvidas[r["id"]][0]
                     and ":" not in urllib.parse.urlsplit(r["audio"]).netloc]
            for r, x in zip(outra,
                            fila.map(lambda r: ouvir(r["audio"]), outra)):
                ouvidas[r["id"]] = x
    diretorio = no_diretorio()
    fora, porta = [], []
    for g in grupos:
        ficam = []
        for r in g["radios"]:
            som, nome = ouvidas[r["id"]]
            servidor = urllib.parse.urlsplit(r["audio"]).netloc
            if "--testar" in sys.argv:
                print("OK" if som else "--", r["nome"], "|", nome, "|",
                      r["audio"])
            if som:
                ficam.append(r)
            elif ":" in servidor and servidor in diretorio:
                porta.append(r["nome"])
                ficam.append(r)
            else:
                fora.append(f"{r['nome']} ({r['audio']})")
        g["radios"] = ficam
    total = sum(len(g["radios"]) for g in grupos)
    print(f"{total} rádios: {total - len(porta)} ouvidas agora, {len(porta)} "
          "confirmadas só no radio-browser.info")
    print(f"Ficam de fora ({len(fora)}):", *fora, sep="\n  ")
    if "--testar" in sys.argv:
        return
    with open("radios.json", "w", encoding="utf-8") as f:
        json.dump({"versao": 1,
                   "atualizado": datetime.date.today().isoformat(),
                   "grupos": grupos}, f, ensure_ascii=False, indent=1)
        f.write("\n")


if __name__ == "__main__":
    main()
