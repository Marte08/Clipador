# Clipador Marte08

Você fala "clipa" na live. O programa corta os 40 segundos anteriores, monta o vídeo vertical (webcam em cima, jogo embaixo, com legenda) e mostra o clipe para você aprovar, ainda durante a live.

## Instalar (Windows, uma vez)

1. Instale o Python 3.12 pelo site python.org. Na primeira tela do instalador, marque **Add python.exe to PATH**.
2. Extraia esta pasta para um lugar fixo, como `Documentos`.
3. Abra `instalar.bat` e espere a mensagem "Pronto!". Ele baixa cerca de 1,3 GB para usar a placa NVIDIA.

Já usava a versão anterior? Feche o programa, copie estes arquivos por cima dos antigos e abra o `instalar.bat` de novo. Seus clipes e contas continuam lá.

Não é preciso instalar o ffmpeg: ele vem junto.

## Usar

Abra `iniciar.bat` antes da live e deixe a janela preta aberta. A página do Clipador abre no navegador.

Na primeira vez, o programa baixa o modelo de voz (cerca de 1,6 GB). Faça isso antes da live, gerando clipes de uma gravação curta. A janela preta mostra se ele está usando a placa de vídeo.

A posição da webcam já vem marcada no canto superior esquerdo, de forma aproximada. Com uma gravação na pasta, contorne a webcam com precisão na aba Layout e clique em **Salvar posição**.

### Ao vivo, direto da Kick

Não precisa de senha: basta o nome do canal, em Ajustes. O programa confere o canal a cada 45 segundos e começa a ouvir quando a live entra no ar.

Se aparecer **"A Kick bloqueou o acesso automático"**, o site está exigindo uma verificação de navegador. O Clipador não tenta passar por ela. Use o caminho do OBS.

### Ao vivo, pelo OBS

1. No OBS, abra Configurações > Saída > Gravação e escolha o formato **MPEG-TS (.ts)**.
2. Em Configurações > Geral, marque **Gravar automaticamente ao transmitir**.
3. Nos Ajustes do Clipador, informe a pasta em que o OBS salva as gravações.

O programa percebe o arquivo crescendo e cria os clipes na hora. Outros formatos, como MP4 e MKV, só são processados quando a gravação termina.

### Lives antigas

Cole o link do vídeo da Kick na página e clique em **Baixar e gerar clipes**. Se a Kick bloquear, baixe o vídeo pelo menu dele no site e coloque o arquivo na pasta das gravações.

Gravações que já estavam na pasta só são processadas quando você clica em **Gerar clipes**.

### Dois formatos de clipe

- **TikTok e Reels:** em pé, com webcam em cima, jogo embaixo e legenda.
- **Tela cheia:** deitado, igual à transmissão e sem legenda, para baixar e mandar aos amigos.

Na aba Ajustes você escolhe qual sai quando fala "clipa", ou os dois. Em cada clipe há um botão para criar a versão no outro formato.

### Layout: abertura e final

Na aba **Layout** você escolhe a telinha que aparece no começo e no fim de cada clipe: os três textos, quantos segundos dura e se ela também vale para a tela cheia. Todo clipe novo já sai assim.

Para mudar os clipes que já estão na lista, clique em **Aplicar nos clipes que estão em revisão**. Em cada clipe também dá para ligar ou desligar a telinha.

### Editar um clipe

Em cada clipe, o botão **Editar** abre o editor. O que você vê nele é o que sai no vídeo.

- **Linha do tempo:** puxe as pontas do vídeo para encurtar ou alongar. Para tirar um trecho do meio, clique em **Dividir aqui** no começo e no fim dele, clique no pedaço e em **Tirar**.
- **Velocidade:** clique em um pedaço do vídeo e escolha de 0,5x a 3x.
- **Texto:** escreva, escolha cor e tamanho e arraste na imagem.
- **Legenda:** corrija palavras e mude cor, tamanho e altura.
- **Zoom:** adicione, arraste ou tire.
- **Música e som:** traga músicas e efeitos do seu PC e ajuste os volumes. Eles ficam guardados na pasta `musicas`.
- **Enquadramento:** webcam e jogo, ou só o jogo.

Teclas: espaço toca, S divide, Delete tira, setas andam, Ctrl+Z desfaz.

Clique em **Salvar e montar** para refazer o vídeo. O TikTok pode tirar o som de vídeos com música comercial; para usar uma música do próprio TikTok, escolha na hora de postar.

### Highlights (Valorant)

A aba **Highlights** é separada dos clipes por voz. Escolha uma live e clique em **Procurar minhas kills**. O Clipador lê o canto da tela em que o jogo mostra quem matou quem, acha as kills em que aparece "Me" e marca quais foram de headshot.

- **Filtros:** só headshot, kills por jogada e tiros por kill. O número de tiros é uma estimativa.
- **Assistir:** clique no play de cada jogada.
- **Descartar:** marque as que não quer e clique em **Descartar**. Elas vão para a lixeira, no fim da lista, de onde você recupera ou exclui de vez.
- **Criar:** marque as que quiser e escolha **Criar um vídeo de cada** ou **Juntar em um vídeo**. Depois é só **Editar** e **Postar**.
- **Como os highlights saem:** tempo antes e depois, enquadramento, zoom na kill e busca automática no fim da live.

Funciona só com Valorant, com a lista de kills visível no canto superior direito.

### Buscar cena

Esqueceu de falar "clipa"? Na aba **Buscar cena**, escolha a live e escreva algo que foi falado na cena, ou o horário dela (1:23:40). Também dá para assistir à live ali mesmo, pular pela régua e clicar em **Criar clipe deste momento**. Veja o trecho, ajuste o começo e o fim e clique em **Criar clipe**.

A busca usa o que foi **falado**, não o que aparece na imagem. Na primeira busca, o programa baixa um modelo pequeno (cerca de 220 MB). A busca por fala só funciona em lives que já foram ouvidas.

Durante a live, o botão **Clipar agora** no topo da página salva os últimos segundos sem precisar falar nada.

### Espaço em disco

Cada live fica salva inteira na pasta das gravações: cerca de 3,5 GB por hora a 8.000 kbps. Apague as antigas quando terminar de revisar os clipes. Os clipes não são apagados junto, mas não dá mais para refazer o corte deles.

## Atualizar

Quando há uma versão nova no GitHub, o botão **Atualizar** aparece no menu, do lado esquerdo. Ele testa a versão nova antes de trocar os arquivos e reabre o programa sozinho. Suas configurações, contas, gravações e clipes não são alterados. Durante uma live, o botão fica travado.

A versão anterior fica guardada em `dados/versao_anterior`.

## Palavras que criam um clipe

Por padrão: "clipa", "clipe", "clipar" e "alguém clipa". Como "clipe" também aparece em conversa, ele ignora frases como "esse clipe", "o clipe" ou "meu clipe". Para mudar as palavras, use a aba Ajustes.

## Se ele não ouvir o "clipa"

- Na aba **Lives**, clique em **Procurar de novo**. Ele ouve a live duas vezes. O que só pareceu um pedido vira clipe na parte **Em dúvida** da aba **Clipes**: clique em **Foi pedido** para ficar com ele ou em **Descartar**.

- Fale a palavra separada, com uma pequena pausa antes.
- No OBS, grave o microfone também em uma faixa de áudio só dele. Se for a faixa 2, coloque `"faixa_microfone": 1` no `config.json` (a contagem começa em 0). A faixa 1 deve continuar com o som completo, porque é ela que vai para o clipe.
- Troque `"modelo": "auto"` por `"large-v3"` no `config.json`. É o mais preciso e o mais lento.
- Use uma frase mais marcante, como "clipa isso", nos Ajustes.

Depois de trocar o modelo ou a faixa, apague os arquivos `fala_*.json` da pasta `dados` para ele ouvir a gravação de novo.

Se o jogo perder desempenho, use `"gpu": false` no `config.json` para o reconhecimento rodar no processador.

## Conectar as contas (opcional)

Sem conectar nada, os clipes aprovados ficam na pasta `aprovados`, com o texto em um `.txt`, prontos para postar.

Os dados das contas ficam no arquivo `credenciais.json`, no seu PC. **Não envie esse arquivo, nem a pasta `dados`, para ninguém.** Feche e abra o Clipador depois de editar.

### Instagram: publica direto como Reel

1. A sua conta precisa ser profissional (Criador de conteúdo ou Empresa) e estar ligada a uma Página do Facebook.
2. Em developers.facebook.com, crie um aplicativo com a API do Instagram usando **login do Facebook**.
3. Gere um token com as permissões `instagram_basic`, `instagram_content_publish`, `pages_show_list` e `pages_read_engagement`, e troque-o por um de longa duração. Ele vence, e aí é preciso gerar outro.
4. Preencha `id_da_conta` (o ID da conta profissional do Instagram, não o @) e `token`.

### TikTok

Cada clipe tem o botão **Postar no TikTok**, que abre uma tela para conferir o vídeo e o texto. Há três formas de postar:

- **Pelo site do TikTok:** funciona sem configurar nada. O Clipador abre o site do TikTok e a pasta com o vídeo, e copia o texto. Você arrasta o vídeo, cola o texto, escolhe o som e posta.
- **Mandar rascunho:** o vídeo chega nas notificações do aplicativo do TikTok, onde você escolhe o som e posta. O texto não vai junto.
- **Postar daqui:** vai direto para o perfil, com texto, visibilidade e música da biblioteca comercial do TikTok.

As duas últimas precisam da conta conectada. Em **Ajustes > Conta do TikTok** há o passo a passo para criar o aplicativo em developers.tiktok.com e colar as chaves.

Limites do próprio TikTok:

- Enquanto o seu aplicativo não passar pela auditoria, "Postar daqui" só funciona com a conta privada e a visibilidade "Somente eu". O TikTok informa que não aprova ferramentas feitas só para a própria conta.
- Escolher música dentro do Clipador exige a permissão `discovery.cml.read`, que o TikTok aprova à parte.
