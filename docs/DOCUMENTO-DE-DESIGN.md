# Blackboard — Documento de Design

Estado na versão **19.5** (dezembro de 2026). Este documento descreve o que o
Blackboard faz, como cada coisa se comporta e porquê. Serve para continuar o
desenvolvimento noutro computador, e para o Claude perceber o programa antes
de lhe mexer.

---

## 1. O que é

O Blackboard é um quadro infinito para juntar referências de design: imagens,
notas, listas de tarefas, tabelas, desenhos e grupos, tudo num só ficheiro
`.blk`. É um fork pessoal do **BeeRef** (Python + PyQt6, licença GPL-3), feito
na branch `bvref` a partir da versão `0.3.4.dev0` do BeeRef.

Quem o usa é um designer de produto/industrial, que trabalha num quadro grande
(o BVR001: cerca de 550 elementos e 320 imagens, 135 MB) em dois computadores.

## 2. Princípios que atravessam tudo

1. **O quadro é a ferramenta; a interface flutua por cima.** As barras de
   botões aparecem junto ao que está escolhido e seguem-no; os painéis
   (camadas, legenda) recolhem-se para uma pega pequena.
2. **O que se mede no ecrã tem sempre o mesmo tamanho, em qualquer zoom.**
   Pegas, linhas da grelha, a distância de encaixe, os botões das notas
   afixadas.
3. **Nada se perde.** Um quadro gravado por uma versão mais nova abre sem
   apagar nada do que não percebe (aparece como elemento vermelho e é
   gravado como estava). Tudo o que se acrescenta ao ficheiro é aditivo: as
   versões antigas ignoram o que não conhecem.
4. **Desfazer é exato.** Cada ação volta exatamente ao estado anterior, incluindo
   encaixes, caixas de grupos e posições.
5. **Fluidez no quadro real.** O objetivo é 16 ms por frame (60 por segundo)
   no BVR001. Memória até 500–700 MB é aceitável.
6. **Mudar o comportamento só quando pedido.** Cada pedido é feito à parte,
   numerado, testado e mostrado antes de ser publicado.

## 3. Os elementos do quadro

### 3.1 Imagens
- Entram por arrastar, colar ou Ctrl+I; chegam com metade da janela de
  tamanho.
- **Um PDF arrastado entra sobre branco** (16.6), como em papel: o Qt lê a
  primeira página com o seu leitor de PDF, que deixa transparente onde nada
  está impresso, e num quadro escuro um desenho a preto mal se via. Só os
  PDF (reconhecidos por `%PDF-` no primeiro kilobyte, `imagecache.is_pdf`);
  um PNG transparente continua transparente. **Com o dobro do detalhe**
  (16.7): o leitor do Qt dá um pixel por ponto (A4 = 595×842 px) e a letra
  pequena desfocava ao aproximar; agora desenha a 2× (`PDF_DETAIL`, A4 =
  1190×1684 px, 0,02 s). No quadro entra do mesmo tamanho, só mais nítido.
- **PDF de várias páginas** (16.8): é uma só imagem, que mostra uma página
  de cada vez. Escolhida a imagem, a barra mostra ‹ 2 / 7 › (só num PDF de
  mais de uma página); as setas do teclado ← → fazem o mesmo, quando nada
  está a ser escrito. Virar uma página desfaz-se com Ctrl+Z e demora ~8 ms.
  - O quadro guarda o **PDF inteiro**, tal como veio, na linha `sqlar` da
    imagem (nome `0012-ficheiro.pdf`), e a página mostrada em `page` no
    JSON. A imagem abre-se do PDF como qualquer outra se abre dos seus bytes
    (`imagecache.PdfPage`): desenhada ao tamanho a que é vista, em branco.
    Exportar as imagens para uma pasta dá o PDF original.
  - Cada página tem o seu tamanho: uma página deitada mostra-se deitada, à
    mesma escala. O recorte mantém-se entre páginas do mesmo tamanho.
  - **Indicador sempre visível** (17.2): "3 / 7" num rótulo escuro no canto
    de baixo à direita do PDF, mesmo sem estar escolhido. Do mesmo tamanho
    no ecrã a qualquer zoom (letra de 11 px), sempre direito, mesmo com o
    PDF virado; esconde-se quando o PDF fica pequeno demais no ecrã para o
    levar. Não entra nas exportações nem na miniatura do ficheiro, que se
    desenham dentro de `scene.drawn_afresh()` (`drawing_afresh`): o Qt não
    diz a um elemento se está a ser desenhado para o ecrã, porque o guarda
    desenhado (`DeviceCoordinateCache`) e aí não lhe passa a janela.
  - "Compact" deixa os PDF em paz (lia só a primeira página como imagem e
    era isso que ficaria guardado).
  - **Ficheiros**: uma versão anterior à 16.8, ou o BeeRef, mostra a
    primeira página (transparente, a 1×) e ignora `page`; o PDF fica no
    ficheiro. Um PDF largado antes da 16.8 continua a ser só a imagem da
    primeira página: é preciso largá-lo outra vez para ter as páginas.
- **Aumentar e diminuir** (13.9): os dois botões de tamanho na barra da
  imagem, ou Ctrl+= / Ctrl+-, fazem a imagem 10% maior ou menor de cada vez,
  à volta do centro (várias imagens crescem juntas, mantendo as distâncias).
  Enquanto se escreve a legenda, fazem o tamanho da legenda. A espessura do
  contorno passou para Images → Thinner / Thicker Outline.
- **Recortar** (Shift+C), **contorno** com cor e espessura, **cinzento** (G),
  opacidade, virar (H / V), redimensionar pelos cantos (mantém a proporção) e
  esticar pelas arestas.
- **Virar na barra** (18.9): dois botões na barra da imagem, a seguir aos
  de tamanho, fazem o mesmo que H e V: virar na horizontal (ao espelho) e
  na vertical (de pernas para o ar), sobre o mesmo sítio, um passo de
  desfazer cada. Viram tudo o que está escolhido, como as teclas. Os
  ícones (`flip_horizontal.svg`, `flip_vertical.svg`) são uma forma e o seu
  reflexo, de um lado e do outro de uma linha de pontos. A legenda de uma
  imagem virada lê-se sempre, por baixo dela (19.1; ver Descrição).
- **Descrição** (caption): faixa por baixo da imagem, com o texto a quebrar
  linha. As quebras de linha são decididas ao tamanho da própria descrição
  e mantêm-se a qualquer zoom, como nos títulos (14.4). Os links na descrição ficam sublinhados e abrem com Ctrl+clique.
  Abre-se com T ou duplo clique. Enquanto se escreve, um duplo clique
  numa palavra escolhe essa palavra (até à 18.9 fechava o Blackboard;
  ver §14).
  - **Sempre legível** (19.1): seja como for que a imagem esteja virada
    ou rodada, a legenda fica por baixo dela como se vê, com as letras
    da esquerda para a direita. Antes, virada ficava ao espelho, e de
    pernas para o ar (V, H e V, ou rodada mais de um quarto de volta)
    ficava por cima, de pernas para o ar. A faixa é desenhada como numa
    imagem direita e depois espelhada ou meia volta pelo meio da imagem
    (`caption_turn`); das maneiras de a pôr escolhe-se a de letras da
    esquerda para a direita (`caption_side_on_board`), vista no quadro,
    por isso conta também uma imagem dentro de um grupo virado. Tudo o
    que usa a faixa onde ela está passa por `caption_area`: desenho,
    clique e duplo clique, links com Ctrl+clique, a linha onde se
    escreve, o contorno, o encaixe e o separador Pins. O Qt não avisa
    uma imagem quando o grupo que a segura vira, por isso quem vira
    avisa o que segura (`tell_turned` em `selection.py`). Rodada à mão
    para lá de um quarto de volta, a faixa salta para a outra aresta.
    Nada muda no ficheiro; no BVR001 nenhuma das 137 legendas estava
    virada.
- Um esboço feito por cima de uma imagem fica preso a ela.
- **Pré-visualização de links** (13.8): colar um endereço web sozinho
  (Ctrl+V) traz a imagem que o site oferece para partilhas (og:image,
  twitter:image ou image_src: a foto do produto, a capa do vídeo), com o
  endereço na descrição, que abre com Ctrl+clique. O link aparece logo como
  nota (14.1); 1 a 2 s depois a imagem toma o lugar dela, centrada onde a
  nota estiver nesse momento, num passo de desfazer próprio (Ctrl+Z volta à
  nota, outro Ctrl+Z tira-a). Se entretanto a nota foi apagada, desfeita ou
  escrita, a imagem não a substitui. O que estiver selecionado continua
  selecionado. Um site sem imagem, ou que recusa programas que não são
  browsers (Amazon, Behance), deixa a nota, com um aviso. Desliga-se em Settings → Images & Items. Só o colar
  vai à internet; nada mais é descarregado. Ver `beeref/link_preview.py`.
  - **Cartão** (18.0): o link chega como um cartão, à maneira da lista do
    Raindrop: o quadrado do meio da imagem à esquerda, recortado, e uma
    faixa à direita com o título da página (negrito, até duas linhas,
    cortado com "…") e o endereço por baixo, numa linha, sem "https://" nem
    "www.", com o ícone do site à frente. Entra com 84 px de altura no
    ecrã, e a faixa tem sempre 3,2 vezes a altura, por isso cartões feitos
    ao mesmo zoom têm o mesmo tamanho e alinham-se numa lista. A faixa é da
    cor da legenda (a mesma escolha de cor); as letras são uma parte da
    altura, por isso um cartão maior lê-se igual, e de muito longe passam
    a barras, como nas legendas. Ctrl+clique em qualquer sítio do cartão
    abre o link. Virado, a imagem passa para o outro lado e as letras não
    ficam ao espelho. Cortar (Shift+C) escolhe na imagem inteira o que o
    quadrado mostra. Num cartão não se escreve legenda.
  - **Largura do cartão** (18.1): arrastar um lado do cartão alarga ou
    estreita só a faixa do texto, como numa nota; a imagem fica quadrada.
    Antes esticava o cartão todo e a imagem ficava deformada. Não há
    arestas em cima e em baixo: a altura é a da imagem, e o tamanho muda-se
    pelos cantos. A faixa vai de 1,5 a 12 vezes a altura e fica guardada
    (`link_card_band`, só quando não é a de origem, 3,2); a 18.0 e
    anteriores desenham a largura de origem.
  - **Título**: o que a página oferece para partilhas (og:title,
    twitter:title), senão o `<title>` dela; no YouTube vem do endereço
    público oEmbed (sem página, sem cookies); no GrabCAD do nome do modelo;
    num PDF do título que o próprio PDF traz, senão do nome do ficheiro;
    numa imagem ligada diretamente, do nome do ficheiro. Sem título, o
    cartão mostra o nome do site. Fica guardado (`link_title`) e entra na
    pesquisa, no nome da camada e na etiqueta de uma imagem afixada.
  - **Cartão ou imagem grande**: com o cartão selecionado, o botão ao lado
    da corrente (premido enquanto é cartão) mostra a imagem inteira, como
    antes, a crescer a partir do canto de cima à esquerda do cartão; outro
    clique volta ao cartão. Também em Images → Show Link as Card / Show
    Link as Big Picture. Vários de uma vez num só passo de desfazer: se
    nem todos forem cartões, ficam todos cartões. As imagens grandes de
    quadros antigos continuam grandes até se carregar no botão.
  - Ficheiro: `link_card` e `link_title` nos dados da imagem. Uma versão
    anterior a 18.0 não os conhece e abre o cartão como a imagem grande
    com o endereço por baixo, sem perder nada.
  - **YouTube** (14.5): na Europa, o YouTube mostra muitas vezes uma página
    de consentimento de cookies em vez do vídeo, e essa página não tem
    imagem. Para vídeos (link normal, youtu.be, Shorts, diretos, YouTube
    Music, telemóvel, incorporado), o código do vídeo é tirado do link e a
    capa vem diretamente de i.ytimg.com (alta resolução, senão a normal, sem
    as faixas pretas), e o ícone de gstatic.com. Mais rápido (0,1 s). Se não
    houver capa, tenta a página. Canais (@nome) e diretos já terminados
    ficam como nota. Não se mexe em cookies.
  - **Lojas e fornecedores** (14.7): muitos não declaram imagem para
    partilhas, ou declaram o logótipo. Por ordem: a imagem declarada (se não
    for logótipo); a do produto nos dados para motores de busca
    (schema.org Product); a imagem principal na página, reconhecida como as
    lojas a marcam (wp-post-image do WordPress, "Zoom" das lojas SAP como
    Kipp e Norelem, "product"/"produto" no nome, itemprop=image, carregada
    primeiro), na versão maior que houver; uma imagem grande que não seja
    banner; por fim o logótipo declarado. Ficam de fora logótipos, ícones,
    bandeiras, pagamentos, certificados, selos, marcadores vazios, SVG, GIF
    e imagens com menos de 100 px. Se uma não se ler (AVIF, que o Qt não
    lê), tenta a seguinte, e a mesma pedida em PNG quando o endereço pede
    "format=auto". Testado: AHP, Meusburger, Kipp, Norelem, Decotrust,
    Puzzle Advance, Fabory, DME com o produto; McMaster com o logótipo;
    Festo e Mouser recusam programas (proteção anti-robôs, não se contorna).
  - **Páginas montadas por JavaScript** (14.8): os dados de que são feitas
    vêm na página (`__NEXT_DATA__` e outros blocos JSON); procura-se lá uma
    imagem cujo campo diga produto e imagem (Misumi: productImageList),
    deixando de fora desenhos de medidas, ícones e logótipos. Os servidores
    da Misumi levam ~10 s por pedido, por isso a imagem chega ~20 s depois
    da nota. **GrabCAD**: para `grabcad.com/library/<modelo>` pergunta-se ao
    endereço público `community/api/v1/models/<modelo>` pela
    `preview_image`, e pede-se a versão "large" (960 px).
  - **Pinterest** funciona como qualquer site (a imagem do pin, 736 px, e o
    ícone). **Google Imagens** (14.6): um link "imgres" traz a imagem
    verdadeira diretamente, com a página de onde vem na descrição; um
    endereço `data:image/...` (o que o browser copia como "endereço" de uma
    miniatura do Google) é colado como imagem e não como nota. O link da
    página de resultados do Google não dá: só existe depois de o browser
    correr o JavaScript, e na Europa pede consentimento. Copiar a imagem,
    ou o endereço dela, funciona.
  - **PDF** (15.7): um link para um PDF (pelo tipo que o site diz enviar,
    ou por o endereço acabar em `.pdf`) entra como a **primeira página**,
    desenhada com 1000 px de largura sobre branco pelo QtPdf, que já vem
    com o PyQt6 (sem peça nova; +5 MB no programa compilado). Um PDF tem
    de chegar inteiro, porque diz onde estão as páginas no fim: por isso
    o limite sobe de 3 MB (o de uma página web) para 40 MB, só quando a
    resposta é um PDF. Medido: datasheet da TI (4,1 MB, 68 páginas) 0,7 s;
    artigo do arXiv 0,3 s; desenhar a página 5–45 ms. Um PDF trancado ou
    estragado fica como nota ("The PDF could not be read"). Sites atrás
    da verificação anti-robôs da Cloudflare ("Just a moment...") também:
    não se contorna.
  - **Voltar a texto** (14.2): com a imagem de um link selecionada (uma
    imagem cuja descrição é só um endereço), aparece na barra dela um ícone
    de corrente, "Show as a text link", também em Images → Show Link as
    Text. A imagem dá lugar à nota com o link, no mesmo sítio; Ctrl+Z
    devolve a imagem. Com várias selecionadas, todas as de links mudam
    juntas, num só passo.
  - **E de volta à imagem** (14.3): uma nota que é só um link (sem título,
    não afixada) mostra o mesmo ícone de corrente na barra dela, "Show the
    link's preview", também em Text → Show Link Preview. Vai buscar a
    imagem e o ícone do site e troca a nota por eles, como ao colar. Uma
    nota a ser escrita é fechada primeiro.
  - **Ícone do site** (14.0) no canto superior esquerdo, num quadrado
    branco de cantos redondos com uma borda ténue (para se ver também sobre
    imagens brancas), com 12% do lado mais curto da imagem. É o ícone do
    separador do browser, no tamanho mais nítido que o site oferecer: um
    ícone de separador com 64 px ou mais, ou desenhado (SVG, lido a
    256 px); senão o ícone para telemóveis (apple-touch-icon, o mesmo
    logótipo maior); senão o maior do separador; senão `/favicon.ico`. Se
    um falhar, tenta o seguinte. Vem ao mesmo tempo que a imagem e não a
    atrasa mais de 6 s; sem ícone, a imagem vem na mesma.
  - Fica guardado no quadro (`link_icon`, PNG até 128 px nos dados da
    imagem). Versões anteriores abrem o quadro e simplesmente não o
    mostram. Não fica espelhado nem deformado ao virar ou esticar a imagem.
- **Memória:** as imagens ficam guardadas comprimidas, como estão no ficheiro,
  com uma cópia pequena (256 px) para desenhar enquanto não há melhor. São
  abertas ao tamanho a que são vistas, em segundo plano, e largadas 30 s
  depois de saírem de vista. Ver `beeref/imagecache.py`. **Nunca** entregar a
  imagem inteira ao `setPixmap` do Qt: foi isso que pôs um quadro de 126 MB a
  ocupar 5,3 GB.
- Formato de gravação: "Best Guess" (PNG para imagens pequenas ou com
  transparência, JPG para o resto), sempre PNG ou sempre JPG. O comando
  "Compact File" passa as imagens a JPG para encolher o ficheiro.

### 3.2 Notas (texto)
- Criar: T (ferramenta de texto) ou Ctrl+T. Começa-se logo a escrever.
- Texto rico (HTML): negrito (Ctrl+B), tamanho (Ctrl+= / Ctrl+-, por
  percentagem), cor das palavras, **destaque** (o botão ao lado do conta-gotas
  na janela da cor, um quadrado branco riscado a vermelho, tira-o; 13.7), cor da caixa (o texto escolhe
  sozinho branco ou preto conforme o fundo), letra da interface ou Ranade.
- **Título:** faixa por cima da nota, com cor, alinhamento (esquerda/centro) e
  tamanho próprios. Duplo clique na faixa para escrever.
- **Links** sublinhados; Ctrl+clique abre no browser.
- **Largura:** arrastar o lado da nota faz o texto quebrar de novo.
- **Como o tamanho do texto funciona** (análise do pedido 152): todo o texto
  tem um tamanho **relativo ao seu próprio elemento**, e é isso que o faz
  funcionar em qualquer escala do quadro.
  - Nota: tamanho no quadro = pontos da letra × escala da nota. Uma nota
    nova recebe a escala que a faz parecer do tamanho normal ao zoom do
    momento (por isso no BVR001 quase todas as notas são de 9 pt, com
    escalas de 1 a 260 000). Ctrl+= / Ctrl+- mudam os pontos; os cantos
    mudam a escala.
  - Título de nota: em pontos da nota (por isso acompanha a escala dela).
  - Título de grupo: proporcional à largura da caixa do grupo × um fator
    próprio. Descrição de imagem: proporcional à largura da imagem
    recortada × um fator próprio. Notas afixadas: pontos fixos das
    definições.
  - Medir tudo em tamanho absoluto no quadro obrigaria a mudar o formato
    do ficheiro e perder-se-ia o "cresce com o seu elemento" -- não é
    melhor. O ponto fraco eram **as passagens de texto de um sítio para
    outro**, que levavam os pontos de onde vinham para um sítio onde esses
    pontos querem dizer outra coisa.
- **Colar dentro de uma nota** (16.1): as palavras ficam com **o tamanho do
  texto onde são postas**. O tamanho da maior parte do que se colou passa
  a ser esse; o resto mantém a proporção (um título colado com o seu
  parágrafo continua maior). Vindo de outro programa (um site, o Word, um
  email) também larga a letra e os fundos dele -- o branco de uma página
  lia-se aqui como destaque -- e fica na letra da nota; a cor segue a caixa
  (texto preto de uma página ficava preto numa nota escura). Vindo de
  outra nota, mantém os destaques. Um só passo de desfazer. Texto simples
  já entrava no formato do cursor. Medido antes: texto colado deste chat
  entrava a 11 pt numa nota de 14 pt.
  - **Linhas vazias** (18.5): uma linha vazia não tem palavras, só o tamanho
    que dá ao que lá se escrever, e o Qt guarda-o à parte. Aumentar a letra
    (Ctrl+= ou os botões) mudava as palavras mas não as linhas vazias. No
    BVR001, 31 das 87 linhas vazias estavam a 9 pt em notas de 14 a 19 pt, e
    o que se colava ou escrevia numa delas entrava a 9 pt: era o "ainda cola
    de outro tamanho" que voltou a aparecer depois da 16.1. Agora aumentar a letra leva as linhas
    vazias junto. As que já estavam assim nos quadros antigos ficam como
    estão no ficheiro, mas o que lá se cola ou escreve entra no tamanho das
    palavras de cima (`size_for_words_at`, `fit_cursor_to_words`). Uma linha
    vazia do tamanho das palavras de cima ou de baixo fica com o dela (o
    espaço por cima de um título continua no tamanho do título).
- **Colar num título ou numa descrição** (16.1): só as palavras, numa linha,
  na letra e tamanho da faixa (antes trazia a formatação copiada até se
  acabar de escrever).
- **Listas:** uma linha começada por "- " passa a lista.
- **Listas de tarefas** (Ctrl+Shift+T): cada linha tem uma caixa; riscar uma
  tarefa leva-a para a faixa de "concluídas", que se recolhe; as tarefas
  arrastam-se pela pega; o botão de números numera as linhas.
  - **As concluídas ficam sempre no fundo da nota** (16.5), por baixo de
    todo o texto, mesmo com tarefas no meio das palavras: marcar uma
    tarefa leva-a para o fim da nota (a seguir à última linha), e a faixa
    "N completed", recolhida ou aberta, fica aí. Na 16.4 a faixa ficava
    logo a seguir às tarefas, no meio do texto; o dono preferiu-a sempre
    no fundo.
  - **Espaçar as linhas** (17.7, por linha desde a 17.8): botão na barra da
    nota e Text → Space Out Lines. A escrever, atua nas linhas que a seleção
    toca, ou na do cursor; com a nota escolhida no quadro, na nota inteira. O
    botão fica carregado se as linhas em causa já estão espaçadas. Fica como
    se houvesse uma linha vazia a seguir à linha, sem haver: nada a apagar, a
    marcar ou a atrapalhar ao arrastar uma tarefa.
    - É uma margem por baixo da linha, da altura da primeira linha dela, por
      isso letras grandes dão um espaço grande (`refresh_line_gaps`). Não há
      margem depois da última linha à vista, ou a faixa das concluídas ficava
      afastada; a linha guarda a marca e ganha o espaço quando vier outra a
      seguir. Nas células de tabelas não há.
    - A marca é o `userState` do bloco no Qt (`LINE_SPACED`), que vai no HTML
      da nota (`-qt-user-state`): o ficheiro, o desfazer e o copiar levam-na
      sem nada de novo no formato. As versões antigas mostram o espaço e
      guardam a marca. Enter e colar passam-na às linhas novas, porque o Qt
      as começa sem ela. Mover uma linha (`move_block`, ao marcar ou arrastar
      tarefas) leva-a consigo; o Qt deixava-a na linha de cima.
  - **Desmarcar devolve a tarefa ao sítio onde estava** entre as que
    faltam (lembrado pelas palavras dela, em `task_places`; não fica no
    ficheiro, e uma marcada antes de abrir o quadro volta para o fim).
  - **Ctrl+Z enquanto se escreve desfaz a marcação inteira**, de uma vez
    (Ctrl+Shift+Z refaz). Era um passo da lista do quadro, que trocava o
    texto todo da nota e com isso apagava tudo o que a escrita podia
    desfazer: o Ctrl+Z não fazia nada, e desfeita aos bocados a marcação
    podia deixar uma caixa sem palavras. Agora é um só passo da própria
    escrita (um "edit block" do Qt, com o census contado de novo lá
    dentro); ao acabar de escrever, o quadro recebe a escrita toda, tarefas
    incluídas, como um passo. Fora da escrita, marcar continua a ser um
    passo do quadro.
- **Tabelas** (Alt+T): cabeçalhos, juntar e separar células, arrastar
  divisórias; colar uma tabela do Excel, Word, Sheets ou Teams cria uma
  tabela.
  - **Colar células numa tabela** (18.5): células copiadas ou cortadas de
    uma tabela (de uma nota, do Excel, ou texto separado por tabs) e
    coladas com o cursor numa célula entram uma por célula, dessa para a
    direita e para baixo, como numa folha de cálculo. Antes iam todas para
    a célula do cursor, como uma tabela lá dentro, e mudar uma coluna de
    sítio obrigava a copiar célula a célula. O que as células tinham é
    substituído; a tabela ganha as linhas e colunas que faltarem. As
    células ficam com o aspeto delas (um cabeçalho continua cabeçalho, uma
    célula colorida mantém a cor e as palavras ficam legíveis nela). Um só
    passo de desfazer. Palavras soltas, uma só célula, ou uma tabela com
    texto à volta continuam a entrar como antes; fora de uma tabela, uma
    tabela colada continua a entrar inteira (`paste_into_cells`). Não há
    "inserir coluna à esquerda": o dono acha bem, e com isto basta inserir
    à direita e mudar a coluna.
- Uma nota escrita ou colada por cima de um grupo entra no grupo.
- **Ortografia** (13.3), em duas línguas ao mesmo tempo, porque as notas
  misturam-nas: uma palavra está certa se qualquer uma a conhecer.
  - **As línguas escolhem-se** em Settings → Miscellaneous (13.4): uma
    primeira e uma segunda, que pode ser "None". No máximo duas: cada uma a
    mais deixa passar mais erros (o erro numa é palavra noutra) e demora
    mais a ler. De início: português de Portugal e inglês.
  - Línguas: português (Portugal), português (Brasil), inglês (britânico e
    americano juntos), espanhol, francês, alemão, italiano. Juntar outra é
    copiar o dicionário do LibreOffice e a lista de erros comuns para
    `beeref/assets/spelling/` e acrescentá-la a `LANGUAGES` em
    `spelling.py`.
  - Ficam prontas na primeira nota editada: menos de 1,5 s cada, 3 s o
    português do Brasil. Mudar de língua com uma nota aberta
    troca os dicionários sem fechar a nota.
  - Enquanto se escreve numa nota, as palavras que nenhuma língua conhece
    ficam sublinhadas a vermelho ondulado. Só durante a edição: o quadro fica
    limpo quando se sai. A palavra que se está a escrever só é julgada
    depois de acabada.
  - Ficam de fora: palavras em MAIÚSCULAS (siglas, títulos), letras soltas,
    endereços web e de email, nomes de ficheiro e pastas, tudo o que tenha
    algarismos. Uma palavra que o dicionário só conhece em maiúsculas ("OK",
    "PDF") também é aceite em minúsculas.
  - Clique direito numa palavra sublinhada: sugestões (primeiro na língua do
    resto da linha, ordenadas pela parecença, e à frente de todas a que só
    acrescenta acentos: "diseno" → "diseño") e "Add to Dictionary". As
    palavras acrescentadas ficam em `words.txt`, na pasta das definições,
    só neste computador.
  - **Correção automática** ao carregar espaço, Enter ou pontuação, só dos
    erros comuns das listas do LibreOffice ("nao" → "não", "teh" → "the"),
    mantendo as maiúsculas escritas. Nunca troca uma palavra que exista em
    qualquer das línguas, nem troca por símbolos (":-)" fica como está).
    Ctrl+Z logo a seguir devolve o que foi escrito.
  - Os dois interruptores estão em Settings → Miscellaneous.
  - Dicionários Hunspell do LibreOffice lidos pelo spylls (Python puro, igual
    no Windows e no Mac). São lidos em segundo plano na primeira vez que se
    edita uma nota; até lá não há sublinhados nem correções.

### 3.3 Desenhos
- Ferramentas: esboço à mão, linha, curva, seta, seta curva, e cinco formas
  (círculo, quadrado, triângulo, pentágono, hexágono — Shift para manter a
  proporção). Esc guarda a ferramenta.
- Cor e espessura na barra que aparece junto ao desenho escolhido.
- **Linhas presas:** a ponta de uma linha ou seta agarra-se a uma nota, grupo
  ou imagem, mostra onde vai prender enquanto se desenha, contorna a caixa em
  vez de a atravessar, e cada ponta arrasta-se sozinha.
  - **Quando prende** (16.0): a ponta largada em cima de uma nota ou imagem,
    ou a menos de 24 px dela **no ecrã** (era em unidades do quadro: no
    BVR001, visto a 1:450, isso era um vigésimo de píxel, e com zoom muito
    perto era longe demais). Um **grupo só prende junto à borda** (12 px):
    por dentro é quadro vazio, e num quadro feito de grupos uma linha
    desenhada dentro de um tinha as duas pontas puxadas para os lados dele
    -- uma curva ficava torta, uma linha encolhia para um ponto. A nota ou
    imagem dentro do grupo ganha ao grupo. Uma linha desenhada por cima de
    um só elemento, de um lado ao outro, não fica presa a ele.
- **O contorno de um esboço feito sobre uma imagem** (17.6): o que fica do
  mesmo tamanho no ecrã (cantos do contorno, pegas) era medido só com a escala
  do próprio elemento (`fixed_length_for_viewport`). Um esboço sobre uma imagem
  tem a escala inversa da dela, por isso o erro era o quadrado da escala da
  imagem: no BVR001, numa imagem de escala 8761, cantos de 58 720 px em vez de
  8, o que arredonda o retângulo numa elipse, e uma área a desenhar de 293 942
  px para uma linha de 343. Agora conta a escala do que está à volta
  (`parent_scale`). Vale também para as pegas de qualquer elemento dentro de um
  grupo com escala.
- **Traços em qualquer zoom** (16.0): o BVR001 vai de -33 a 277 milhões de
  unidades e é trabalhado a 1:450 e até 1:260 000. O Qt deixa de desenhar
  um traço cujo caminho tem milhões de unidades (medido: a partir de 1:10 000
  nada aparece), por fino que fique no ecrã -- só as pontas das setas, que
  são preenchidas, se viam. Os desenhos são agora traçados já nos píxeis da
  janela (`BeeDrawItem.paint`), onde os números são pequenos em qualquer
  zoom; a espessura no ecrã é a mesma. Clicar neles sempre funcionou.

### 3.4 Grupos
- Ctrl+G agrupa, Ctrl+Shift+G desagrupa. Caixa colorida com margem e cantos
  proporcionais ao conteúdo. Grupos dentro de grupos.
- **Título** opcional: com título, há uma faixa por cima, por onde o grupo se
  agarra. **Sem título** não há faixa: agarra-se pela aresta de cima (16 px no
  ecrã), onde o cursor mostra a mão. Duplo clique nessa aresta abre a faixa
  para escrever um título.
- O que está dentro escolhe-se e edita-se diretamente; o interior vazio é
  quadro (começa uma seleção por retângulo).
- **Um grupo e o que está dentro dele nunca ficam escolhidos juntos**
  (`let_groups_speak_for_their_contents`). Escolhidos um a seguir ao outro,
  fica o último; escolhidos de uma vez -- por um retângulo ou Select All --
  fica o grupo. **Corrigido na 16.9:** o retângulo escolhe tudo de novo a
  cada movimento do rato, e era tomado por escolhas sucessivas: num
  movimento ficava o grupo, no seguinte o que estava dentro, e onde se
  largava o rato decidia. Num retângulo grande ficavam escolhidos os
  subgrupos sem o grupo de fora, e Ctrl+G tirava-os do seu grupo (no BVR001:
  232 elementos tirados do seu grupo). O que se larga também já não avisa a
  janela um a um: cada aviso a fazia redesenhar-se, e um só movimento do
  rato no BVR001 demorava 6 a 25 s (agora 0,1 s).
- **Agrupar nunca tira nada do grupo onde está** (16.9,
  `gathered_for_grouping`). Elementos de grupos diferentes, ou uns num grupo
  e outros não, levam o grupo inteiro deles para o grupo novo, até ao
  ponto onde se encontram; elementos todos do mesmo grupo continuam a fazer
  um grupo dentro desse. Para tirar algo de um grupo: Alt ao arrastar.
- **Trancar:** um grupo trancado é uma peça só.
- Arrastar um elemento para cima de um grupo põe-no lá dentro; Alt ao
  arrastar tira-o. Colar dentro de um grupo também.
- **Desfazer um apagar devolve o elemento ao grupo onde estava** (18.5), do
  tamanho e no sítio em que estava, com a caixa do grupo como estava. O Qt
  tira um elemento do grupo ao tirá-lo do quadro, e o Ctrl+Z devolvia-o ao
  quadro solto, com a escala e a posição próprias, que dentro de um grupo
  o grupo multiplica: num grupo a um quarto do tamanho, voltava quatro
  vezes maior e noutro sítio. No BVR001, 277 dos 401 elementos em grupos
  estão em grupos que os aumentam ou encolhem. O mesmo valia para o Cortar, para
  uma nota que ficou vazia ao escrever e para um desenho feito em cima de
  uma imagem (`DeleteItems`).
- **Desagrupar deixa tudo onde se via** (18.5), mesmo num grupo aumentado,
  encolhido, rodado, espelhado ou mexido, solto no quadro ou dentro de
  outro grupo. Cada elemento ficava com a escala e a posição próprias, que
  só faziam sentido dentro do grupo desfeito: um grupo a metade do tamanho
  e mexido punha o que tinha a dobrar do tamanho, onde estava antes de o
  grupo ser mexido. Agora cada um fica com o que o grupo lhe fazia
  (`UngroupItems`). O Ctrl+Z devolve o grupo ao grupo onde estava -- o Qt
  tira-o de lá ao tirá-lo do quadro, e voltava solto -- com as caixas de
  todos como estavam, incluindo a do grupo de fora, que ao sair dele se
  reajustava sem o subgrupo.
- Cada grupo guarda quando foi criado e editado (aparece no painel de
  camadas).

### 3.5 Páginas
Um ficheiro pode ter várias páginas (17.4), cada uma um quadro novo do zero,
com um separador numa faixa no topo da janela. No código chamam-se *sheets*
(`beeref/sheets.py`), porque "página" já é a de um PDF.

- **O que é de cada página:** os elementos, o desfazer, as notas afixadas e o
  separador Pins, a legenda, e onde se estava a olhar (zoom e posição). A cor
  de fundo e a grelha são do programa, iguais em todas.
- **Separadores:** clique muda de página, arrastar muda a ordem, duplo clique
  dá nome. Botão direito: nome, **cor do separador**, nova página, apagar. O
  "+" acrescenta uma. Ctrl+Shift+N nova; Ctrl+PgDown e Ctrl+PgUp seguinte e
  anterior. Muitas páginas deslizam em vez de se esconderem num menu.
- **A cor é só do separador:** não toca no fundo nem em nada da página.
- **Mudar de página** termina o que estava a ser escrito (fica guardado, como
  ao clicar fora) e larga a seleção. O que se copia pode colar-se noutra página
  (o quadro de colagem interno passa de uma para a outra).
- **Apagar uma página não se desfaz:** por isso pergunta, se tiver alguma coisa.
  Dar nome, cor ou ordem também não têm desfazer, mas contam como alterações
  por gravar (`sheets.changed`). Mudar de página não conta.
- **Numa página vazia** não aparece a lista de ficheiros recentes nem um `.blk`
  largado abre diretamente, porque substituiriam o ficheiro todo. Gravar
  continua disponível, se outra página tiver alguma coisa.
- **Só a página atual:** a pesquisa, o painel de camadas e as exportações
  trabalham na página que se vê.
- **Abre** na página em que foi gravado; as outras ajustam-se ao ecrã quando se
  vai lá a primeira vez.
- **No ficheiro:** um ficheiro de uma só página, sem nome nem cor, fica
  exatamente como antes. Com páginas: `sheets` em `blackboard_meta` (nomes, cores,
  legenda e Pins de cada uma menos a primeira, que os tem onde sempre teve) e
  a tabela `blackboard_item_sheets` (em que página está cada elemento das
  outras páginas). Um elemento sem linha nessa tabela está na primeira.
- **Versões anteriores à 17.4 e o BeeRef** abrem o ficheiro com os elementos de
  **todas as páginas misturados num só quadro**. Não se perde nada, e gravar lá
  mantém a página de cada um; o que lá se acrescentar fica na primeira. Mas
  um "Save As" numa versão antiga junta tudo de vez.

### 3.6 Stamps
Marcas postas num elemento: **ponto de interrogação** (amarelo), **olho**
(azul), **cruz** (vermelho), **visto** (verde), **aviso** (laranja, 19.1),
**ampulheta** (roxo, 19.1) e **texto** (branco, até 10 letras). Só o
símbolo, sem fundo, com um contorno escuro a seguir a forma, que o deixa
legível em cima de uma imagem de qualquer cor. As formas são desenhadas
pelo programa (`stamp_symbol`), as mesmas no quadro, nos botões e no
cursor; o "?" e o texto usam a letra Blackboard Sans, que vai com o
programa, para serem iguais no Windows e no Mac. O aviso e a ampulheta
têm ainda um desenho escuro por dentro, da cor do contorno
(`stamp_marks`): o "!" do triângulo, a areia da ampulheta (o que resta
em cima, o monte em baixo e o fio a cair). Feito como buraco na forma,
o "!" ficava tão grosso como o contorno e colava ao ponto.
- **Pôr:** o botão do carimbo na barra de ferramentas abre uma faixa com
  os sete, como a das formas (o de texto em último). Escolhido um, o
  cursor passa a ser ele e
  cada clique num elemento põe-lhe esse stamp, centrado no clique. A
  ferramenta fica na mão para o seguinte; Esc ou a seta guardam-na. O de
  texto pergunta as palavras antes (oferece as últimas); sem palavras,
  não muda de ferramenta. Num texto com mais de 3 letras, o cursor mostra
  "Aa".
- **Stamps de palavras guardados** (19.4): a janela que pede as palavras
  tem "Save in this board", ligado de origem; as palavras ficam numa
  lista do quadro. Com a lista não vazia, o "Aa" abre um menu por baixo
  dele: as palavras guardadas (a que está na mão com um visto -- só
  essa, porque uma caixa vazia ao lado de cada uma fazia a lista parecer
  um formulário), depois "New Word Stamp..." (a janela de sempre; a
  palavra nova vai para o fim da lista) e "Remove Saved Stamp", com cada
  uma. Escolher uma põe-na na mão sem perguntar nada; clicar fora do
  menu não muda nada. Com a lista vazia, o "Aa" vai direto à janela,
  como antes. A janela já não oferece as últimas palavras se estiverem
  na lista: estão a um clique no menu. Uma palavra repetida fica uma vez
  só.
  - **É do quadro** (escolha do dono, em vez de ficar no computador):
    a mesma lista em todas as páginas, gravada no ficheiro, e por isso
    igual nos dois computadores. Juntar ou tirar palavras não é um passo
    de anular, como mudar o nome de uma página; põe o `*` no título.
    Um quadro novo começa sem nenhuma (`SheetBook.stamp_words`,
    `choose_stamp_text`, `widgets/stamp_words.py`).
  - **No ficheiro:** a chave `stamp_words` da tabela `blackboard_meta`,
    uma lista JSON, só num quadro que tenha alguma -- tirada a última, a
    chave sai. Ao abrir, fica só o que for texto não vazio, uma vez cada;
    uma lista ilegível abre o quadro sem nenhuma. **Compatibilidade:** as
    versões até à 19.3 ignoram a lista. Gravar lá por cima do mesmo
    ficheiro deixa-a como estava; "Save As" numa dessas versões
    perde-a.
- **A faixa vem para junto do rato** (19.1): abre debaixo da barra de
  ferramentas; posto um stamp, passa a ficar logo por cima dele (por
  baixo, se não houver espaço), como a barra de um desenho acabado de
  fazer, e segue-o quando o quadro mexe. Pôr vários, cada um diferente,
  era uma ida ao canto e volta por cada um (no registo do dono: escolher,
  pôr, Esc, voltar à barra). Com Ctrl+Z vai para o stamp posto antes, e
  sem nenhum volta para debaixo da barra. Fechada (Esc, a seta, outra
  ferramenta), abre outra vez debaixo da barra (`StampToolBar`).
- **Ctrl+Z com a ferramenta na mão** (19.1): o cursor continua a ser o
  stamp (ou a cruz das ferramentas de desenho). Até à 19.0 passava a
  seta, como se a ferramenta tivesse sido guardada, mas o clique
  seguinte ainda punha um stamp: o Ctrl+Z passa por
  `cancel_sample_color_mode`, que tirava o cursor sem olhar para a
  ferramenta. Desfazer um stamp mede 10 a 13 ms no BVR001, já com o
  quadro redesenhado.
- **Em quê:** no elemento mais de dentro onde se clica -- numa imagem
  dentro de um grupo vai para a imagem; o grupo só o recebe na faixa do
  título ou no interior vazio. Clicar num stamp põe o novo no mesmo
  elemento. Quadro vazio e notas afixadas não levam stamps (aparece um
  aviso).
- **Tamanho:** sai com 40 px no ecrã (`SCREEN_SIZE`), seja qual for o zoom
  -- o que se está a ver é o que se carimba, ao zoom a que se vê. Depois
  cresce e encolhe com o quadro e com o elemento. Escolhido, só os cantos
  respondem, e só para o tamanho.
- **Sempre direito:** o elemento pode rodar, espelhar-se ou esticar-se; o
  stamp acompanha o sítio onde está nele mas fica direito e na proporção.
  Do que o elemento lhe faz só passa o tamanho (a raiz da área: esticar 4×
  numa direção faz o stamp 2× maior). Os comandos de rodar, espelhar e
  esticar não lhe fazem nada.
- **Vai com o elemento:** é um filho dele, como um esboço numa imagem:
  arrasta-se, copia-se, apaga-se e volta com Ctrl+Z com ele, e fica sempre
  por cima dele. Pode ser arrastado para outro sítio do mesmo elemento;
  **largado em cima de outro elemento, passa para esse** (pela mesma
  regra do clique, `put_dropped_stamp`), com o mesmo tamanho no quadro.
  Ficando no primeiro, seria desenhado por baixo do que estivesse por
  cima dele, e deixava de se ver. Largado no quadro vazio, continua no
  seu elemento; o Alt não o solta. O Ctrl+Z devolve-o ao elemento e ao
  sítio de onde veio.
  Escolhido junto com o elemento (por exemplo, num retângulo de seleção),
  conta como parte dele: copiar não o duplica (`selectedItems`).
- **Num grupo:** não conta como coisa dentro do grupo (`bee_children`): a
  caixa não cresce à volta dele, não aparece no painel de camadas, e
  desagrupar leva-o com o grupo (o Ctrl+Z devolve os dois).
- **No ficheiro** (tipo `stamp`, com `kind` e, no de texto, `text`): preso
  ao elemento como um esboço a uma imagem (`parent_group`). **As versões
  anteriores e o BeeRef mostram cada stamp como um aviso vermelho de
  erro** ("Item of unknown type: stamp"), solto e longe do elemento;
  gravar lá não o perde.
- **Um tipo de stamp que a versão não conhece** (gravado por uma mais
  nova) aparece como "?". **Até à 19.0, o aviso e a ampulheta aparecem
  como "?", e gravar lá transforma-os em "?" de vez** -- essas versões
  gravavam o tipo que mostravam. Desde a 19.1 o tipo é gravado como veio
  (`stored_kind`), com as palavras que trouxer, por isso os stamps que
  vierem depois já não se perdem assim.

## 4. Ver e navegar
- **Zoom** com a roda (invertido de origem), suavizado ao longo de alguns
  frames; Ctrl + botão do meio para zoom arrastado. 1 = ver tudo, 2 = ver a
  seleção.
- **Até onde se aproxima** (16.2): até o canto mais afastado do quadro ficar
  a mil milhões de píxeis do ponto de onde o Qt conta (`PIXEL_LIMIT`), e
  nunca mais do que 1 unidade = 10 000 px (`MAX_ZOOM`). Era até o quadro
  inteiro medir 10 milhões de píxeis de lado: no BVR001 (382 milhões de
  unidades) o zoom parava a 2,8 % e as primeiras imagens ficavam com 23 px.
  Agora vai a 281 % (a mais pequena com 2200 px); um quadro perto da origem
  vai até ao fim. Para lá disto o Qt deixa de conseguir deslocar: conta os
  píxeis em números inteiros, até 2 mil milhões, e passado isso trava-os e
  limita-se a centrar. Ir ainda mais longe obrigaria a mudar o ponto de onde
  a janela conta para junto do que se vê; experimentado, o Qt volta a
  centrar pelas suas próprias contas a cada mudança de zoom, e ficou de
  fora. "Ajustar à seleção" de algo minúsculo e longe fica nesse limite.
- **Trackpad (Mac):** dois dedos deslocam o quadro, à distância que os dedos
  andaram e continuando a deslizar depois de os levantar; a pinça faz zoom
  no ponto debaixo dos dedos, de imediato (sem a suavização da roda). É como
  no Affinity e no Illustrator. A roda de um rato continua a fazer zoom, e
  no Windows nada muda: o programa distingue os dois pelas fases do gesto,
  que só um trackpad de Mac (ou um Magic Mouse) envia. Com Shift, os dois
  dedos fazem o que a roda faria.
- **SpaceMouse** (3Dconnexion) para deslocar e fazer zoom, com velocidade e
  inversão nas definições.
- **Grelha** de linhas ou de pontos, com espaçamento que acompanha o zoom
  (passa suavemente entre níveis). Cor, tamanho e estilo nas definições.
- Cor do quadro configurável. Ecrã inteiro (F11), sempre por cima, mover a
  janela (Ctrl+M), esconder menu e barra de título.
- **Fast Reading: início das palavras a negrito** (18.6). View → Fast Reading
  (Ctrl+Shift+B) põe a negrito as primeiras letras de cada palavra, no
  estilo da leitura biónica.
  - **Onde se aplica:** às notas, tarefas, tabelas e descrições das
    imagens, em todas as páginas e em todos os quadros. Fica lembrado
    neste computador e não faz parte do quadro.
  - **Quantas letras ficam a negrito:** 1 nas palavras até 3 letras, e
    depois cerca de metade (4 → 2, 5–6 → 3, 7–8 → 4, 9–10 → 5, 11 ou mais
    → 6).
  - **Fica de fora:** os títulos (em Ranade, já a negrito), o texto em
    Ranade e o texto numa letra que o computador não tem. O texto que já
    está a negrito fica igual.
  - **Nada mexe:** as letras a negrito ocupam a largura das normais, por
    isso as linhas partem nos mesmos sítios. Medido nas 139 notas do
    BVR001: nenhuma mudou de linhas nem de altura; as notas sem largura
    fixa mudam até 1,8 px, por causa do kerning da Segoe UI.
  - **Rapidez:** ligar leva 77 ms e desligar 36 ms.
  - **Como funciona:** não se formata nada. As notas passam a ser
    desenhadas numa letra própria, a **Blackboard Reading**, que faz isto
    sozinha: é a Blackboard Sans com uma gémea a negrito de cada letra, e
    uma regra OpenType (`calt`) que troca as primeiras letras de cada
    palavra pelas gémeas. É gerada por `tools/make_reading_font.py`, com o
    fontTools, que só serve a essa ferramenta.
  - **O ficheiro não muda:** as notas dizem em que letra cada pedaço está
    escrito. Ligar põe "Blackboard Reading" à frente dessa lista, em cada
    pedaço desenhado na letra das notas, e desligar tira-o. Tudo o que sai
    de uma nota (gravar, desfazer, copiar) sai sem ele, por isso o ficheiro
    é igual com e sem negrito (`reading.py`).
- **Ecrã de boas-vindas** com os quadros recentes; cartão de atalhos ao
  arrancar (F1 para voltar a ver). O cartão vai buscar as teclas aos
  comandos de cada vez que aparece, por isso mostra um atalho tal como foi
  mudado em Settings → Keyboard & Mouse, e deixa de fora um comando a que
  se tirou o atalho (`widgets/shortcuts_hint.py`). Só os de rato (Alt +
  arrastar, Shift + arrastar, Ctrl + clique) estão escritos lá, porque não
  se podem mudar. Quando se acrescenta um atalho que importa, junta-se ao
  cartão o nome do comando.
- **Barra de ferramentas móvel** (19.2): os botões estão numa caixa, com o
  mesmo aspeto do separador Pins, que se agarra pela **pega** de pontos no
  início e se põe em qualquer sítio da janela. Com o rato a menos de 60 px
  do lado esquerdo ou direito da janela fica **vertical**, encostada a esse
  lado (a 20 px); longe dos lados volta a ficar deitada. A pega está no
  início nos dois sentidos, por isso fica debaixo do rato ao virar. Não
  sai da janela, e fica por baixo das pegas dos painéis (camadas,
  legenda) quando estas estão à vista.
  - **Onde ficou** é deste computador, não do quadro: fica nas definições
    (`View/tool_bar_place`), contada a partir do canto da janela mais
    perto, como o leitor do Spotify -- uma barra posta em baixo à direita
    fica em baixo à direita quando a janela muda de tamanho. Nada muda nos
    ficheiros. De origem: deitada no canto de cima à esquerda, como antes.
  - **As faixas** de formas e de stamps abrem por baixo do botão; com a
    barra em baixo, por cima; com ela vertical, ao lado, do lado de dentro
    da janela, à altura do botão.
  - O separador Pins e a barra "guardado noutro sítio" desviam-se dela
    onde quer que esteja (ver §6 e §9).

## 5. Escolher, mover e redimensionar
- Clique escolhe; **Shift junta** à seleção; **Ctrl tira**. Ctrl+A escolhe
  tudo (um grupo conta por tudo o que tem dentro).
- Pegas: cantos redimensionam mantendo a proporção; arestas esticam (imagens)
  ou mudam a largura (notas); fora dos cantos roda (Shift ou Ctrl rodam aos
  saltos).
- Ordem: PgUp leva ao topo, PgDown ao fundo; escolher um elemento não o traz
  para cima.
- **Painel de camadas** (Ctrl+J): árvore com os grupos, arrastar para
  reordenar, mudar nomes, cores das entradas como as dos elementos.
- **Legenda** do quadro (Ctrl+L): cores com significado, que também aparecem
  no seletor de cor.
- **Encaixe entre elementos (Shift ao arrastar):** uma aresta a menos de
  10 px no ecrã da aresta de outro elemento encaixa e ficam a tocar; lado a
  lado alinha topos ou fundos, um por baixo do outro alinha esquerdas ou
  direitas. Uma linha fina mostra o encaixe. Conta-se a descrição das
  imagens e a faixa do título das notas.
- **Encaixe na grelha (Shift+G, botão na barra, View → Snap to Grid):** o que
  se move ou redimensiona cai nas linhas da grelha que se veem, por isso o
  passo segue o zoom (100 a 100 %, 25 a 300 %, 400 a 25 %, com o tamanho de
  grelha 100). Com Shift ao mesmo tempo, um elemento perto ganha.
- Arrumar imagens: Optimal / Horizontal / Vertical / Square, com intervalo
  configurável; igualar alturas, larguras ou tamanhos (Shift+H / W / S).

## 6. Notas afixadas (Pins)
- **Ctrl+P** afixa a nota à janela: fica sempre à vista, seja qual for o zoom
  ou o sítio do quadro. Ctrl+P de novo desafixa (volta ao quadro com o
  tamanho que tinha lá).
- Todas ficam num **separador "Pins"**, que se arrasta pelo cabeçalho e fica
  preso ao canto mais próximo da janela. O "–" (ou **Ctrl+Shift+P**) recolhe o
  separador.
- **Nunca por baixo da barra de ferramentas** (19.2): a barra é um widget
  por cima da janela e o separador é desenhado no quadro, por baixo dela.
  Arrastado para cima até lá, o cabeçalho -- por onde se arrasta e se
  recolhe -- ficava tapado e não havia como o tirar de lá (aconteceu no
  BVR001). Agora, onde ficaria por baixo da barra, pára 8 px abaixo dela
  -- ou acima, com a barra na metade de baixo da janela, ou ao lado, do
  lado de dentro, com ela vertical -- e a altura que pode ter conta só com
  o espaço desse lado (`pins_tab_clear_of_bar`, `pins_tab_room`). O sítio
  que o ficheiro guarda não muda: um quadro gravado com o separador lá em
  cima abre com ele logo abaixo da barra, e ele volta ao seu sítio quando
  a barra sai de lá.
- **Arrumação:** cada nota fica à esquerda do separador ou a 8 px à direita de
  outra, e sobe até ficar a 8 px da que está por cima. Nunca se sobrepõem; ao
  abrir, minimizar ou alargar uma, as encostadas acompanham. Largar uma nota
  em cima de outra troca-as; o separador mostra onde vai ficar.
- **Arrastar para fora desafixa** (19.3): largada com o meio fora do
  separador (mais de 40 px dele), a nota sai dos Pins e fica no quadro
  exatamente onde foi largada, com o tamanho com que se via na mão -- não
  o que tinha no quadro antes de ser afixada, que com outro zoom pode ser
  um pontinho ou enorme. Conta o meio e não a nota toda porque uma nota
  larga (a "Workload" do BVR001) teria de ir muito longe para sair do
  separador por inteiro. Com o meio ainda junto ao separador, fica
  afixada e arruma-se como antes; o separador não mostra onde vai ficar
  enquanto ela está fora, porque se vê onde fica. É um passo de anular,
  como desafixar: Ctrl+Z devolve-a ao seu lugar nos Pins. Uma etiqueta
  (nota minimizada) arrastada para fora sai aberta, com o canto onde a
  etiqueta foi largada. Antes, largada longe, voltava ao seu lugar. O
  botão de desafixar e o Ctrl+P continuam a pô-la onde se vê, com o
  tamanho que tinha no quadro (`pin_drop` → `('board',)`,
  `drop_pinned_note`, `unpin_note(item, at)`).
- Cada nota **minimiza** para uma etiqueta com a cor do título.
- Os botões de minimizar e desafixar **aparecem ao passar o rato**, dentro da
  faixa do título (ou no canto, sem título).
- **Tamanho igual:** todas mostram o texto ao tamanho definido em Settings →
  Images & Items → "Pinned Note Text Size" (14 pt de origem); o título fica
  um pouco maior.
- A arrumação, a posição do separador e se está recolhido ficam gravados no
  quadro.
- **Scroll** (18.4): um separador mais alto do que a janela fica com a
  altura que cabe -- do sítio onde o canto o põe até 8 px do outro lado da
  janela, nunca menos de metade dela -- e o que não cabe vê-se com scroll:
  - a **roda do rato** por cima do separador desce e sobe (3 linhas de
    20 px por cada clique da roda; um trackpad, pelos seus próprios
    pixels). Só enquanto há mais para ver e sem teclas carregadas; de resto,
    a roda faz no separador o que faz no quadro;
  - uma **barra fina** no espaço à direita mostra onde se está, e
    arrasta-se; carregar ao lado dela salta para lá;
  - **a escrever**, o separador acompanha a linha do cursor; **a
    pesquisa** traz a palavra encontrada para a vista.
  - O que sobe fica cortado por baixo do cabeçalho do separador e o que
    desce no fundo dele, e só a parte à vista aceita o rato
    (`ItemClipsToShape`, com `pin_clip` em `shape()`): o corte põe-se sobre
    a imagem guardada da nota, por isso o scroll não volta a desenhá-la.
    As etiquetas das notas minimizadas são cortadas da mesma maneira
    (`setMask`) e os botões de uma nota escondem-se se a faixa do título
    estiver fora da vista. A barra de botões de uma nota afixada fica à
    altura do que se vê dela.
  - Quanto desceu é de cada página e não fica no ficheiro: recolher o
    separador guarda-o, e um separador que volta a caber recomeça em cima.
    Medido no BVR001 com a nota "Shell" (1425 px num separador de
    728 px): ~15 ms por clique da roda, com a janela desenhada.
- **Imagens afixadas** (15.8): qualquer imagem -- sobretudo a de um link,
  como a primeira página de um PDF -- afixa-se como uma nota: Ctrl+P, ou o
  pino na barra da imagem. Fica no mesmo separador, ao lado das notas, com
  **240 px de largura** no ecrã seja qual for o zoom; os botões de tamanho
  (Ctrl+= / Ctrl+-) alargam-na ou estreitam-na (80 a 1200 px, sem passo de
  desfazer: é arrumar a janela). Sem pegas nem recorte enquanto afixada.
  Recolhida, a etiqueta diz a descrição (o endereço) ou o nome do
  ficheiro. Ctrl+clique abre o link como sempre. **Virada** (18.9),
  continua no seu lugar do separador: era posta pelo seu próprio canto
  de cima à esquerda, que depois de virar fica do outro lado, e a imagem
  saía meio para fora do separador. Agora é posta pelo canto que se vê
  em cima à esquerda (`place_pinned_note`).
- **Trocar entre link em texto e link com imagem mantém-no afixado**, no
  mesmo lugar do separador: a nota de um link afixada passa a imagem
  afixada, e a imagem afixada volta a nota afixada (cada uma ao tamanho do
  seu tipo). Desfazer devolve o que estava.
- A barra de botões de uma nota ou imagem afixada fica **ao lado do
  separador**, à altura do elemento: por cima dele tapava o que estivesse
  acima no separador.
- O afixar vive em `PinnableMixin` (`items.py`), partilhado por notas e
  imagens; cada uma diz o que é dela (`pin_rect`, `pin_label_text`,
  `pin_label_color`, `pin_controls_place`). Ficheiros: uma imagem afixada
  guarda `pin` como as notas (mais `width`); uma versão antes da 15.8
  mostra-a no quadro, no sítio onde foi vista.

### Leitor do Spotify (15.2, local desde 15.3)
- **Ctrl+Shift+M**, o botão da nota musical no fim da barra de ferramentas
  (15.4; fica carregado enquanto o leitor está à vista) ou View → Show
  Spotify Player mostram um pequeno leitor por cima do quadro: capa, música, artista, uma linha de quanto já tocou,
  anterior / play-pausa / seguinte e o volume. A roda do rato por cima dele
  muda o volume, não o zoom. Arrasta-se por qualquer sítio fora dos botões
  e fica preso ao canto mais próximo da janela; de origem, em baixo à
  direita. Sem nada a tocar, um botão "Open Spotify". Clique direito: abrir
  o Spotify, esconder. Se estava à vista ao fechar, volta a estar ao abrir.
- **Andar para trás ou para a frente na música** (16.3): a linha de quanto
  já tocou arrasta-se, ou clica-se num ponto dela. Debaixo do rato engrossa
  e mostra um botão redondo; enquanto se arrasta diz o tempo ("1:23 /
  3:45") e não avança sozinha; ao largar, o leitor vai para lá e a linha
  mostra-o logo. Windows: pelos mesmos controlos de música
  (`try_change_playback_position_async`, em centenas de nanossegundos), só
  quando o leitor diz que deixa -- o Spotify deixa. Mac: `set player
  position` do Spotify, em segundos. Quando o leitor não deixa, a linha não
  se agarra e arrastá-la move o leitor, como o resto dele. A linha tem 12 px
  de altura para se apanhar com o rato e continua a pintar-se toda (não faz
  o quadro redesenhar-se).
- **Lê o que toca no próprio computador** (`beeref/nowplaying.py`): sem
  conta, sem entrar, sem Premium e sem limite de pessoas. A 15.2 falava com
  o Spotify pela internet, o que obrigava cada pessoa a ser acrescentada à
  mão pelo dono da app no site do Spotify (no máximo 5); nunca foi
  publicada. Tocar dentro do Blackboard exigiria um navegador embutido com
  a proteção de cópia do Spotify, que o do Qt não tem.
- **Windows:** pelos controlos de música do sistema (os que aparecem ao
  carregar nas teclas de volume), com o `winrt`. Vê qualquer leitor (o
  Spotify, um vídeo no navegador...): Spotify a tocar ganha, depois
  qualquer coisa a tocar, depois o Spotify em pausa. O volume é o do
  computador, lido e mudado pelo áudio do Windows com `ctypes` -- o
  Windows não deixa um programa mudar o volume de outro. O Spotify só diz
  a posição de 4,5 em 4,5 s; entre as duas, a linha avança sozinha, nunca
  mais de 10 s para lá do que ele disse.
- **Mac:** pergunta à app do Spotify com AppleScript (`osascript`), tudo
  numa só pergunta. Nunca abre o Spotify: só pergunta se já estiver aberto,
  e não pergunta nada se não estiver instalado (perguntar por uma app que
  não existe faz o Mac perguntar onde está). Na primeira vez o Mac pergunta
  se o Blackboard pode controlar o Spotify; a frase vem de
  `NSAppleEventsUsageDescription` no `Blackboard.spec` -- sem ela o Mac
  recusa sem perguntar. A capa vem pelo endereço que o Spotify dá. O volume
  é o do Spotify. **Não testado num Mac real**: só a leitura da resposta,
  com respostas simuladas.
- **Nunca atrasa o quadro:** as perguntas são feitas numa linha de
  execução à parte, uma de cada vez (2–3 ms cada no Windows), de 1 em 1 s
  com a janela em uso, de 4 em 4 s sem ela, e nada com o leitor escondido
  (nem é criado até ser mostrado). A capa só é lida quando a música muda e
  é guardada a 128 px. A linha do progresso pinta-se a si própria por
  inteiro (`WA_OpaquePaintEvent`) e o botão play só muda de ícone quando
  muda de estado. Medido com o Spotify a tocar: 0 pinturas do quadro por
  trás do leitor em 5 s.
- O `winrt` (MIT, ~1,8 MB) só entra no Windows (`sys_platform == 'win32'`
  no `pyproject.toml`); sem ele, ou num sistema sem forma de saber, o
  leitor diz "Not available on this computer" e o resto não muda.

## 7. Pesquisar
- **Ctrl+F** abre a barra; **F3** / Find Next / Previous percorrem os
  resultados. Procura nas notas, nos títulos de notas e grupos e nas
  descrições das imagens.
- Cada resultado é escolhido e o zoom põe uma linha do texto encontrado com
  **30 px de altura no ecrã** (`MATCH_LINE_PIXELS`, 17.3), com a palavra no
  meio da janela. Se o texto encontrado não couber assim, afasta até ocupar
  80% da janela (`MATCH_MOST_OF_WINDOW`). Numa nota afixada, abre-a sem mexer
  no quadro.
  - Era 15% da largura da janela para a largura da palavra: as letras
    dependiam do comprimento dela. No BVR001, numa janela de 1400 px: "Add"
    com linhas de 156 px, um título de grupo com 9 e uma descrição com 15
    (medidas pela faixa inteira, da largura da imagem). Agora, 30 em todos.
    Cada elemento diz a altura de uma linha sua (`search_line_height`).
- **Go Back** (14.9): na barra de pesquisa, volta à vista (ampliação e
  centro) e à seleção de antes do primeiro salto da pesquisa, mesmo depois
  de passar por vários resultados. Fica ativo só quando há para onde
  voltar. Abrir a barra de novo começa uma pesquisa nova; fechá-la esquece
  o caminho de volta. Uma nota apagada entretanto não volta a ser
  selecionada.
- **Onde procurar** (18.3): um menu na barra, a seguir à caixa do texto --
  **Everywhere**, **Only pinned** (só o que está no separador Pins, notas
  e imagens afixadas) ou **Not pinned** (só o quadro). Mudar de opção com
  uma palavra escrita salta logo para o primeiro resultado dessa opção e
  recomeça a contagem; sem palavra, só fica escolhida. A escolha é da
  barra, como a palavra: fica ao fechá-la, ao mudar de página ou de
  quadro, até a aplicação fechar, e não se grava no ficheiro. Com a barra
  fechada, o F3 usa-a e a notificação diz "(only pinned)" ou
  "(not pinned)", porque não há menu à vista que o diga
  (`text_search_scope`, `in_text_search_scope`).
- **Por stamp:** um segundo menu na barra -- **No stamp filter**, **Any
  stamp**, ou um dos sete. Com um escolhido, só se encontra o que tem
  esse stamp; **sem nada escrito, percorre todos** os elementos que o têm,
  e o zoom mostra cada um inteiro, com os stamps (`zoom_to_stamped`). As
  palavras de um stamp de texto contam como palavras do elemento onde
  está, com ou sem filtro (`text_search_stamp`, `carries_stamp`, `says`).
- **Emails** (19.5): o mesmo menu tem **Emails** logo a seguir a **No
  filter** (antes "No stamp filter"). Só encontra as notas feitas de
  emails arrastados (`mail` nos dados); sem nada escrito, percorre-as
  todas (`passes_filter`).

### 7.1 Perguntar ao Claude (19.4)
- O Claude (o chat da app Claude e o Claude Code) lê os quadros e responde
  a perguntas sobre eles -- "porque virei a bateria ao contrário?" --
  citando o que está escrito, onde (página e grupo) e quando. **Só lê**:
  abre o ficheiro só para leitura e nunca muda um quadro; o Blackboard nem
  precisa de estar aberto.
- **Como funciona:** o Claude arranca `Blackboard.exe --mcp`, que não abre
  janela e fala com ele pelo protocolo MCP (mensagens JSON, uma por linha,
  pela entrada e saída do programa). Escrito à mão em `board_mcp.py`, sem o
  pacote MCP para Python: quatro ferramentas não justificam um servidor web
  e uma dúzia de bibliotecas dentro da aplicação.
- **As quatro ferramentas:**
  - `list_boards` -- os quadros abertos neste computador (a lista de
    recentes do Blackboard), o último primeiro.
  - `read_board` -- tudo o que está escrito num quadro, por página e
    grupo, pela ordem de leitura (de cima para baixo, depois da esquerda
    para a direita): notas, títulos, descrições das imagens, stamps, e
    as datas de cada um. As tarefas aparecem como `[x]` feita e `[ ]` por
    fazer, as tabelas com `|` entre células. O BVR001 inteiro são ~47 000
    caracteres (~12 000 tokens), lidos em 30 a 50 ms: cabe numa pergunta,
    e é o melhor para "porquê", em que a resposta pode não usar as
    palavras da pergunta.
  - `search_board` -- procura palavras, sem ligar a maiúsculas nem a
    acentos e em qualquer parte da palavra ("bater" encontra "baterias",
    "furacao" encontra "Furação"). Primeiro o que tem todas as palavras;
    se nada tiver, o que tiver algumas, e diz isso. As palavras dos grupos
    à volta contam.
  - `board_timeline` -- o que foi feito e editado, o mais recente
    primeiro, entre duas datas se dadas. Diz quantos elementos ficaram de
    fora por não terem datas.
- **Sem dizer qual quadro**, é o último aberto; pode-se dizer o nome
  ("BVR001") ou o caminho de um `.blk`.
- **Ligar o Claude:** Help → **Connect to Claude...**, uma vez em cada
  computador. Pergunta antes, e depois diz o que fez:
  - na app Claude, junta o Blackboard às definições dela
    (`claude_desktop_config.json`, que a app da Microsoft Store guarda em
    `%LOCALAPPDATA%\Claude-Data\claude_*`), mantendo tudo o resto; é
    preciso fechar e voltar a abrir a app;
  - no Claude Code, pelo próprio programa dele (`claude mcp add --scope
    user`), para todas as pastas; as sessões novas já o têm. O ficheiro de
    definições do Claude Code é reescrito por cada Claude Code aberto, e
    uma mudança feita ao lado podia perder-se.
  - Diz ao Claude para arrancar a cópia **instalada**
    (`%LOCALAPPDATA%\Programs\Blackboard\Blackboard.exe`), não a que
    está a correr, que pode ser um zip aberto nas Transferências. Corrido
    do código, aponta para o código (pelo `pythonw`, que não abre janela
    de consola).
- **Datas:** só o que foi feito ou editado a partir da 19.4 tem datas (ver
  Ficheiros); os grupos têm-nas há mais tempo. As respostas dizem quando
  um elemento não tem data.

## 8. Copiar e colar
- Copiar texto para outros programas leva o título e as listas com as caixas
  (`[ ]`, `[x]`) e os números, como aparecem no quadro.
- **Copiar e colar linhas de uma lista de tarefas** (18.5). Palavras de uma
  linha (não a primeira) copiadas e coladas na caixa nova por baixo da
  lista deixavam uma caixa vazia no meio: essa cópia era do Qt, que põe
  uma linha vazia à frente (até no texto simples) e leva as palavras como
  a tarefa que a linha é, que o Qt cola numa linha própria. Agora o
  Blackboard copia ele também as palavras dentro de uma linha: só as
  palavras, como se veem, sem linha vazia nem caixa
  (`words_for_other_programs`), e coladas entram na linha onde está o
  cursor. Linhas inteiras copiadas voltavam com o "☐" escrito nas
  palavras (que é para outros programas) e uma linha "☐ " a mais: a cópia
  leva agora também uma versão só para o Blackboard
  (`application/x-blackboard-note`), com as tarefas como tarefas, que a
  colagem numa nota prefere. Os outros programas recebem o mesmo que
  antes.
- **Emails arrastados** (19.5). Cada email fica uma nota com o assunto no
  título e um envelope no lado direito do título; um clique no envelope
  abre o email. Notas com 380 px de largura no ecrã; vários emails ficam
  um por baixo do outro, num só passo de desfazer. Ver `beeref/mail_drop.py`.
  - **Do Outlook novo**: o Outlook novo é uma página web numa janela, e ao
    arrastar um email só entrega o assunto e o código do email (formato
    "Chromium Web Custom MIME Data Format", JSON
    `multimaillistconversationrows` com `subjects` e `latestItemIds`) --
    nem quem enviou, nem o texto, nem o ficheiro. O nome muda com a vista:
    da lista de conversas vem `multimaillistconversationrows` (com
    `latestItemIds`, o último email da conversa), da lista de emails
    soltos vem `maillistrow` (com `itemIds`, o próprio email). Aceita-se
    qualquer entrada com `subjects` e uma das duas listas -- só a
    primeira forma era conhecida, e arrastar da outra vista não fazia
    nada. A nota fica com o
    assunto e "Email in Outlook", e o envelope abre
    `https://outlook.office365.com/owa/?ItemID=<código>&exvsurl=1&viewmodel=ReadMessageItem`,
    que é o endereço que a própria Microsoft dá a esse código. Os endereços
    `outlook.office.com/mail/deeplink/read/<código>` e `/mail/id/<código>`
    foram experimentados e abriam só a caixa de entrada. O código é o
    "imutável" da Microsoft: o email mudado de pasta no Outlook continua a
    abrir pelo envelope (confirmado pelo dono, 19.5). Ler o email
    inteiro exigiria ligar o Blackboard à conta Microsoft; ficou de fora.
  - **Ficheiro `.eml`** (Ficheiro → Guardar como, no Outlook): a nota tem
    "From <quem> · <dia> <hora>", o texto do email sem as respostas
    citadas por baixo (corta na linha de `____`, "De:"/"From:", "Original
    Message", "On … wrote:"/"Em … escreveu:"), no máximo 1500 letras, e a
    lista dos anexos. O ficheiro inteiro fica guardado dentro da nota
    (`mail.eml`, em base64 nos dados da nota), por isso o envelope abre o
    original, com anexos, no programa dos `.eml` (o Outlook), a partir de
    uma cópia na pasta temporária "Blackboard emails". O quadro cresce
    com o tamanho de cada email guardado. Ficheiros `.msg` (o Outlook
    clássico) não são lidos: precisavam de uma peça nova.
  - Ficheiro: a chave `mail` nos dados da nota (`{link}` ou `{eml, name}`);
    o BeeRef e versões anteriores ignoram-na e mostram a nota normal.
- Copiar uma imagem leva a descrição; copiar um grupo leva tudo o que tem.
- Colar põe o que foi copiado onde está o rato.
- **Imagens copiadas numa pasta** (18.5): Ctrl+C numa pasta do Windows (ou
  do Finder) e Ctrl+V no quadro trazem as imagens, como arrastá-las. A
  área de transferência leva os ficheiros e também os caminhos em texto,
  e só o texto era lido: aparecia uma nota com os caminhos. Só ficheiros
  do computador; um endereço copiado do browser continua a ser um link, e
  caminhos escritos como texto continuam a dar uma nota. Colar dentro de
  uma nota a escrever continua a pôr os caminhos como texto.
- **Várias imagens com o quadro visto de longe** (18.5): as imagens novas
  são arrumadas lado a lado (`arrange_optimal`, com o rpack), que conta em
  números inteiros de 32 bits no Windows. Com o BVR001 visto inteiro, uma
  imagem nova mede centenas de milhões de unidades; a arrumação rebentava
  a meio, as imagens ficavam umas por cima das outras e o passo de
  desfazer ficava aberto (tudo o que se fazia a seguir entrava nele, e o
  quadro deixava de poder ficar "gravado"). Agora mede-se numa unidade
  que deixa a maior em alguns milhares, arredondando para cima para nada
  se sobrepor -- à escala habitual é a unidade do próprio quadro, e nada
  muda. E o passo de desfazer fecha-se sempre, aconteça o que acontecer.
  Valia para colar e para arrastar.
- **O que se copia de dentro de um grupo volta do tamanho com que se via**
  (18.5). Um grupo aumenta, encolhe, roda e espelha o que tem dentro, e a
  cópia nasce fora de qualquer grupo com a escala e a posição próprias do
  original, que lá dentro o grupo multiplicava. No BVR001 uma nota copiada
  de um subgrupo voltava 5,2 vezes maior. Agora a cópia leva também o que
  os grupos lhe faziam (`board_place`, guardado no momento de copiar,
  porque o Cortar já a tirou do grupo quando se cola), e vários elementos
  copiados juntos ficam nas mesmas posições uns dos outros.

## 9. Ficheiros
- Os quadros gravam-se em **`.blk`** (abre também os `.bee` do BeeRef). São
  bases de dados SQLite: as imagens numa tabela `sqlar`, as propriedades de
  cada elemento em JSON, e uma tabela `blackboard_meta` com a versão que
  gravou, a legenda e o separador de Pins.
- Gravar só escreve o que mudou. Cada quadro leva uma miniatura de como estava
  a ser visto. Ao fechar com alterações, oferece gravar.
- **Nunca** voltar a ler os elementos por uma lista de tipos conhecidos: foi
  isso que apagou grupos e desenhos duas vezes.
- **Quadros numa pasta que sincroniza** (Google Drive, OneDrive, Dropbox,
  iCloud): a sincronização é da app de cada serviço, não do Blackboard --
  é o que o PureRef, o BeeRef e os programas de CAD fazem, e ligar uma
  conta Google obrigava a registar uma app na Google, com a sessão a cair
  de 7 em 7 dias até ela ser verificada. O Blackboard trata do problema
  que essas pastas trazem: o mesmo quadro gravado em dois computadores.
- **Marca de gravação** (15.5): cada gravação deixa no ficheiro um número
  inventado para ela (`save_mark` em `blackboard_meta`; os ficheiros
  continuam a abrir em versões que não o conhecem). A janela lembra o
  tamanho, a hora e a marca do ficheiro tal como o leu ou gravou
  (`fileio/ondisk.py`); tamanho ou hora diferentes, com outra marca (ou sem
  marca), quer dizer que foi gravado noutro lado. Uma app de sincronização
  que só lhe toca muda a hora, não a marca.
- **Nunca grava por cima de outra versão sem perguntar** (15.5): Ctrl+S
  com o ficheiro gravado noutro lado desde que foi aberto pergunta "Saved
  somewhere else": **Save as a Copy...** (sugere ao lado, com o nome do
  computador: `BVR001 (PEDRO-PC).blk`), **Replace It** ou Cancel. Porque
  gravar só escreve o que mudou: escrito dentro da versão do outro
  computador, apagava o trabalho de lá sem aviso (medido: a nota de lá
  desapareceu). Substituir escreve o quadro inteiro de novo. Save As para
  outro sítio não pergunta.
- **Aviso de versão nova** (15.6): de 2 em 2 s, e ao voltar à janela, a
  janela pergunta ao disco o tamanho e a hora do ficheiro (só isso; o
  ficheiro só é aberto, para ler a marca, quando mudam). Mudado e igual em
  duas vezes seguidas -- para não ler um ficheiro ainda a chegar --,
  aparece uma barra ao meio, em cima (por baixo da barra de ferramentas,
  se esta estiver deitada em cima): "This board was
  saved somewhere else", com **Reload** e ✕ ("not now", até mudar de
  novo; gravar continua a perguntar). Com alterações por gravar: **Save
  Mine as a Copy...** e **Reload, Losing Mine**. Reload lê o quadro de
  novo no mesmo zoom e no mesmo sítio, sem ajustar à janela. Nunca recarrega
  sozinho: é quem trabalha que escolhe quando o quadro muda.
- Exportar: imagem do quadro (PNG, etc.) e SVG.
- **Datas de cada elemento** (19.4): notas, imagens, stamps e desenhos
  guardam quando foram criados e quando o que dizem mudou pela última
  vez, como os grupos já faziam. Servem a timeline que o Claude lê pelo
  MCP do quadro, e aparecem no painel de camadas, ao passar o rato.
  - **Editar é mudar palavras:** o texto de uma nota, o seu formato
    (incluindo marcar uma tarefa), o título, a legenda de uma imagem. Mudar
    só a cor de uma legenda, mover ou redimensionar não conta. Sair de
    uma nota sem lhe mexer também não. O Ctrl+Z devolve a data que havia,
    porque uma edição desfeita não é edição; refeita, fica com a hora em
    que foi feita (`commands.EditDates`).
  - **Os elementos antigos não têm data:** abrir um quadro não lhes
    inventa a hora a que foi aberto (aparece "unknown"). Os grupos
    continuam como eram: um grupo antigo fica com a data em que foi
    aberto pela primeira vez. Uma nota antiga editada passa a ter a data
    da edição. No BVR001, em 18/12/2026: 143 notas, 634 imagens, 13
    stamps e 7 desenhos sem data; os 110 grupos com data, desde 17/08.
  - Uma cópia tem as datas do original: as palavras foram escritas
    quando ele foi.
  - **No ficheiro:** `created` e `modified` no JSON de cada elemento, ao
    lado do resto. **Compatibilidade:** uma versão até à 19.3 abre o
    quadro como sempre, mas um elemento que ela grave perde as datas
    (escreve só o que conhece). Os grupos não perdem as suas.

## 10. Desempenho (porque é que o quadro é rápido)
- **Cada nota conta as suas linhas uma vez por alteração** (tarefas, maior
  letra) em vez de dezenas de vezes por frame.
- **Cada elemento fica guardado já desenhado** (`DeviceCoordinateCache` do Qt,
  ligado em `SelectableMixin.init_selectable`). O scroll só repõe essas
  imagens. **Regra:** tudo o que muda o aspeto de um elemento tem de chamar o
  seu `update()`, mesmo que o elemento em si não tenha mudado (por exemplo: a
  cor do quadro, ou escolher um segundo elemento, que tira as pegas ao
  primeiro). Quando um elemento vai mudar de tamanho, o desenho guardado é
  deitado fora (`SelectableMixin.prepareGeometryChange`), por causa de um
  defeito do Qt com elementos maiores que a janela.
- **Zoom rápido:** quando começa um zoom, tira-se uma imagem do quadro e é ela
  que aumenta ou diminui; o quadro fica nítido 160 ms depois de parar, ou ao
  primeiro clique ou tecla (`BeeGraphicsView.start_quick_zoom`).
- Exportações e miniaturas desenham tudo de raiz (`scene.drawn_afresh()`).
- **Respostas guardadas até mudarem** (15.0): o Qt pede a cada imagem o seu
  tamanho centenas de vezes por frame; a altura da descrição e o tamanho da
  imagem ficam guardados até `prepareGeometryChange` (e a espessura do
  contorno, que às vezes é posta diretamente). O tamanho do quadro inteiro
  (`scene.itemsBoundingRect`) fica guardado até um elemento se mexer, mudar
  de tamanho, entrar ou sair (as notas afixadas não contam); "ajustar à
  janela" mede sempre de novo.
- **Grelha num só pedido** (`drawRects`) em vez de um por linha.
- **A imagem do zoom rápido** é desenhada pelo caminho normal da janela
  (`viewport.render`), que aproveita o que cada elemento tem guardado, em vez
  de `QGraphicsView.render`, que redesenha tudo: o início de cada zoom
  deixou de levar ~100 ms.
- **Letras pequenas demais para ler** (abaixo de 2,5 pontos no ecrã, ~3 px)
  são desenhadas como uma barra ténue por linha (notas, descrições,
  títulos); abaixo de 0,5 nada. Nunca numa nota a ser escrita. Com o quadro
  inteiro à vista, todas as notas do BVR001 ficam abaixo de 1 px, e
  desenhá-las letra a letra era metade do tempo que o quadro levava a ficar
  nítido depois de um zoom.
- Medição (`scratchpad/perf/bench.py`, cópia do BVR001 com 419 imagens,
  115 notas e 68 grupos, janela 1700×1000): quadro inteiro à vista, mover
  9 → 3,5–4 ms por frame (pior 108 → 14 ms), zoom 24 → 6–7 ms (pior
  150 → 55–70 ms). Com só 2 núcleos os números são iguais: o limite é o
  desenho numa só linha de execução, não o processador.
- **Abrir um quadro grande** (15.1): 5,9 → 1,4 s no BVR001. O registo
  (log) escreve sem perguntar ao disco o tamanho do ficheiro a cada linha
  (`BeeRotatingFileHandler.emit` conta o que escreveu); as cópias pequenas
  das imagens abrem-se em paralelo enquanto o ficheiro é lido
  (`imagecache.small_copy`, até 4 de cada vez e sempre um núcleo a menos
  que o computador tem, deixado à janela); as pausas para a janela receber
  o que já foi lido são de 2 ms com o `time.sleep` do Python, porque as de
  10 ms do Qt duravam 16; a barra de progresso é redesenhada no máximo 25
  vezes por segundo; as linhas de registo de cada elemento passaram ao nível
  `trace`, que não é escrito; e cada elemento só pede as definições quando
  precisa delas. A memória depois de abrir fica igual.
- Números no BVR001 (12.2): scroll 13–17 ms, zoom a aproximar 9–13 ms, a
  afastar ~35 ms; memória 400–560 MB.

## 11. Versões, instalação e os dois computadores
- `VERSION` em `beeref/constants.py` **só sobe 0.1 quando se publica**
  (regra do dono desde 4 de dezembro de 2026), num commit feito logo antes
  do `tools\release.ps1`: um número de versão é sempre uma versão
  publicada. Até aí subia em cada commit.
- `tools\release.ps1` verifica o estilo e os testes, compila com
  PyInstaller, faz `dist\Blackboard-<versão>.zip`, instala neste PC e marca a
  tag. Publicar é um passo à parte: `git push origin bvref --tags` e
  `gh release create`.
- O zip tem `Install.cmd`, que copia para
  `%LOCALAPPDATA%\Programs\Blackboard\Blackboard.exe` (caminho fixo) e
  associa os `.blk`. Sem direitos de administrador nem Python.
- **Abrir os quadros com duplo clique no .blk**, e não a partir de cópias em
  Downloads: é assim que abrem sempre na versão mais nova.
- O executável não é assinado: o **Smart App Control** do Windows pode
  bloqueá-lo (num dos PCs foi desligado).

### 11.1 Mac (processadores Apple, M1 e seguintes)
- Não se compila a partir do Windows: é um Mac do GitHub que o faz
  (`.github/workflows/build.yml`), sozinho, sempre que uma versão é
  publicada, e junta `Blackboard-<versão>-mac.zip` à release. Instala-se
  arrastando o `Blackboard.app` para a pasta Aplicações.
- A aplicação não é assinada: na primeira vez o Mac recusa abri-la, e é
  preciso autorizar em Definições do Sistema → Privacidade e Segurança →
  "Abrir mesmo assim".
- **O mesmo quadro tem de ficar igual nos dois sistemas.** As notas são
  escritas em Segoe UI, que o Mac não tem; no Mac são desenhadas com a
  **Blackboard Sans**, que vem dentro do programa. É uma cópia da Selawik
  (a letra gratuita que a Microsoft fez para substituir a Segoe UI): as
  mesmas larguras letra a letra, e a altura de linha acertada pela da Segoe
  UI (`tools/make_note_font.py`). O Mac mede os tamanhos em pontos de outra
  maneira (72 por polegada em vez de 96), por isso o programa pede-lhe que
  os meça como o Windows. Medido no Mac do GitHub: as mesmas notas saem com
  a mesma largura, a mesma altura e o mesmo número de linhas.
- No Mac, Ctrl é a tecla Cmd e Alt é a tecla Option; o cartão de atalhos e
  o ecrã de boas-vindas dizem-no assim.
- Teclas que o Mac não tem ou guarda para si: apagar responde também à
  tecla delete do MacBook (que é o Backspace), e o ecrã inteiro também a
  Control+Cmd+F (o F11 é do macOS). PgUp/PgDown fazem-se com Fn+setas, e
  F1/F3 com Fn. Cmd+H é do macOS (esconder a aplicação), por isso a ajuda
  só responde a F1.
- No Mac há um só Blackboard aberto: um quadro aberto com duplo clique
  toma o lugar do que está na janela, depois de perguntar se é para gravar.
- **Não funciona no Mac:** o SpaceMouse (a leitura foi escrita para
  Windows).
- Ninguém aqui tem um Mac: a compilação abre a aplicação, tira uma
  fotografia ao ecrã e guarda-a com o zip, para se ver antes de anunciar.

## 12. Mapa do código
| Ficheiro | O que faz |
|---|---|
| `beeref/__main__.py` | Arranque, janela principal, menus |
| `beeref/view.py` | A vista: zoom, scroll, ferramentas, barras, Pins, pesquisa, zoom rápido |
| `beeref/scene.py` | O quadro: seleção, ordem, grupos, arrastar, encaixes |
| `beeref/sheets.py` e `beeref/widgets/sheet_tabs.py` | As páginas de um ficheiro e os separadores delas |
| `beeref/items.py` | Imagens, notas, grupos, desenhos, stamps, títulos, descrições, tarefas, tabelas |
| `beeref/selection.py` | Pegas, redimensionar, rodar, esticar, contorno de seleção |
| `beeref/imagecache.py` | Imagens comprimidas e abertas ao tamanho visto |
| `beeref/spelling.py` e `beeref/assets/spelling/` | Ortografia: dicionários, sugestões, erros comuns |
| `beeref/reading.py` e `tools/make_reading_font.py` | Fast Reading: a letra que põe o início das palavras a negrito, e quando as notas são desenhadas nela |
| `beeref/nowplaying.py` e `beeref/widgets/spotify_player.py` | Leitor do Spotify: o que toca no computador e os botões; a janela dele |
| `beeref/board_mcp.py` | O Claude a ler os quadros (MCP), e o Connect to Claude |
| `beeref/mail_drop.py` | Emails arrastados do Outlook ou em `.eml`, e abri-los |
| `beeref/commands.py` | Os passos de desfazer/refazer |
| `beeref/actions/` | Menus, atalhos e o que cada um chama |
| `beeref/fileio/` | Ler e gravar `.blk`, exportar |
| `beeref/config/` e `beeref/widgets/settings.py` | Definições e a janela delas |
| `beeref/widgets/` | Barras, painéis (camadas, legenda), separador Pins, pesquisa |
| `tools/release.ps1`, `tools/Install.cmd` | Publicar e instalar |
| `Blackboard.spec` | Compilação com PyInstaller |
| `tests/` | ~2500 testes (pytest) |

## 13. Atalhos
| Atalho | Ação |
|---|---|
| Ctrl+N / Ctrl+O / Ctrl+S / Ctrl+Shift+S | Novo, abrir, gravar, gravar como |
| Ctrl+Shift+E | Exportar o quadro |
| Ctrl+I | Inserir imagens |
| T / Ctrl+T | Escrever uma nota |
| Ctrl+Shift+T | Lista de tarefas |
| Alt+T | Tabela |
| Ctrl+B, Ctrl+= / Ctrl+- | Negrito, texto (ou imagem) maior / menor |
| Ctrl+Z / Ctrl+Shift+Z | Desfazer / refazer |
| Ctrl+C / Ctrl+X / Ctrl+V / Del | Copiar, cortar, colar, apagar |
| Ctrl+A / Ctrl+Shift+A | Escolher tudo / nada |
| Ctrl+G / Ctrl+Shift+G | Agrupar / desagrupar |
| PgUp / PgDown | Levar ao topo / ao fundo |
| Ctrl+F / F3 | Pesquisar / resultado seguinte |
| Ctrl+Shift+N | Nova página |
| Ctrl+PgDown / Ctrl+PgUp | Página seguinte / anterior |
| Ctrl+P / Ctrl+Shift+P | Afixar nota / recolher separador Pins |
| Ctrl+J / Ctrl+L | Painel de camadas / legenda |
| Ctrl+Shift+M | Leitor do Spotify |
| Ctrl+Shift+B | Fast Reading (início das palavras a negrito) |
| Shift+G | Encaixe na grelha |
| Shift + arrastar | Encaixar noutro elemento |
| Alt + arrastar | Tirar um elemento do grupo |
| Ctrl + clique | Abrir um link |
| Shift+C | Recortar imagem |
| G | Cinzento |
| H / V | Virar na horizontal / vertical |
| S | Apanhar uma cor do quadro |
| Shift+H / Shift+W / Shift+S | Igualar alturas / larguras / tamanhos |
| 1 / 2 | Ver tudo / ver a seleção |
| R | Repor a escala, rotação e viragem dos escolhidos |
| Roda / Shift+roda / Ctrl+Shift+roda | Zoom / deslocar na horizontal / na vertical |
| Botão do meio / Ctrl + botão do meio | Deslocar / zoom arrastando |
| Trackpad do Mac: dois dedos / pinça | Deslocar / zoom |
| F11 / Ctrl+M | Ecrã inteiro / mover a janela |
| F1 | Ajuda e atalhos |

Os atalhos podem ser mudados em Settings → Keyboard & Mouse.

**Conhecido:** Shift+O está atribuído a duas ações (arrumar "Optimal" e
"Outline" da imagem). Quando dois comandos partilham um atalho, o Qt pode
não executar nenhum — está por resolver.

## 14. Armadilhas já conhecidas
- **Uma imagem RGB32 tem de ter o byte da transparência a 255 em todos
  os píxeis** (19.4). O formato promete-o, e o Qt conta com isso: ao pôr
  a cinzento uma imagem que não o cumpre, com cores que não são
  cinzentas, lê para lá do fim de uma tabela. Rebenta quando essa leitura
  cai fora da memória do programa, o que depende de onde a tabela ficou:
  em 8 de cada 30 arranques. Os testes faziam a imagem de exemplo com
  `QImage(10, 10, Format_RGB32)`, que deixa os píxeis com o que estava na
  memória, e rebentavam de vez em quando em `in_grey` (4 de 30 corridas
  desse teste; 0 de 40 depois de a preencher). As imagens a sério
  cumprem a promessa: as 635 do BVR001, abertas como o Blackboard as
  abre, e as de 32 bits que o Windows põe na área de transferência, a que
  o Qt põe o byte a 255 ao abrir. Uma imagem feita no código ou num teste
  tem de ser preenchida (`fill`) ou pintada toda antes de usada.
- **Um Blackboard arrancado de dentro da app Claude grava as definições
  numa cópia privada** (19.4). A app Claude da Microsoft Store corre os
  programas que arranca num espaço seu: o que eles escrevem de novo em
  `%APPDATA%` vai para
  `%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Roaming`, e
  daí em diante é essa cópia que eles leem, não a verdadeira. O Qt grava
  as definições escrevendo um ficheiro novo e trocando-o pelo antigo, por
  isso basta uma gravação. O MCP, que o Claude arranca, deixava de ver os
  quadros recentes do dono ("No board has been opened"). O MCP nunca grava
  definições; um Blackboard aberto a partir do Claude Code para mostrar
  uma mudança tem de ter uma pasta de definições sua (`--settings-dir`,
  com uma cópia das verdadeiras). A cópia privada antiga ficou de lado
  como `Blackboard.ini.set-aside`.
- **O que sai do quadro tem de sair do ecrã, por mais longe que o quadro
  vá** (19.1). Um stamp desfeito ficava desenhado até outra coisa ser
  desenhada por cima ("demora a desaparecer"). Tirar um elemento pede ao
  Qt que redesenhe o quadro inteiro, e o quadro, como o Qt o mede
  (`QGraphicsScene.sceneRect`, que só cresce), inclui tudo o que lá
  esteve. No BVR001 havia 5 stamps postos com a 18.7 e redimensionados
  pelo canto, atirados a 10^47 a 10^296 unidades (o erro corrigido na
  18.8; ver Stamps): o quadro media 10^301 unidades. O Qt conta o que
  redesenha em píxeis inteiros, que acabam nos dois mil milhões, e um
  pedido maior é largado sem aviso: nem um redesenho em 1,5 s depois de
  cada Ctrl+Z. Agora, quando o que mudou não cabe nessa conta, redesenha-se
  a janela toda (`repaint_beyond_count`, em `on_scene_changed`): 10 a 25
  ms depois do Ctrl+Z. Notar que o retângulo do quadro da vista
  (`recalc_scene_rect`, `QGraphicsView.setSceneRect`) não é o da cena; é
  o da cena que o Qt usa para redesenhar tudo. As medidas: no ecrã, nunca
  com `window.grab()` (que redesenha tudo e esconde o problema), mas com
  `screen.grabWindow`, ou contando os eventos de pintura.
- **Um erro que ninguém apanha avisa, e o Blackboard continua** (19.1).
  O BeeRef registava o erro e fechava a aplicação
  (`handle_uncaught_exception` em `__main__.py`), e um erro pequeno
  parecia um "crash": o do duplo clique na legenda fechou-a durante meses.
  Agora fica registado na mesma e a janela mostra um aviso, "Something
  went wrong", com o erro e os pormenores (Show Details), que pode ficar
  aberto enquanto se trabalha. Cada erro é contado uma vez (um erro no
  desenho repete-se a cada frame), e nunca há dois avisos ao mesmo tempo.
  O aviso abre depois de o erro passar, não no meio dele. Sem janela
  aberta (no arranque), fecha como antes. O registo está em
  `%APPDATA%\Blackboard\Blackboard.log` (o Claude vê outra cópia dessa
  pasta; lê-se a de verdade pelo terminal).
- **A linha onde se escreve uma legenda ou um título não é um elemento
  do quadro** (19.0). Um duplo clique nas palavras de uma legenda, ou do
  título de um grupo ou nota, enquanto se escreviam, caía nessa linha; o
  quadro perguntava-lhe se abria (`is_editable`), ela não sabia responder,
  e o erro fechava o Blackboard. Acontecia ao clicar várias vezes seguidas
  numa legenda. Agora o duplo clique vai para a linha, que escolhe a
  palavra, como em qualquer texto a ser escrito.
- **O Qt não avisa um elemento quando o que o segura roda.** Um stamp
  fica direito desfazendo a rotação, o espelho e o esticar de quem o
  segura, mas só é chamado quando muda ele próprio. Quem roda, espelha,
  muda de tamanho ou de grupo endireita os stamps que tem, e os dos
  elementos dentro dele (`keep_stamps_upright` em `selection.py`). Um
  quadro que nunca teve stamps não procura nenhum (`uses_stamps`).
- **A posição de um elemento está guardada em quem o segura, não no
  quadro** (18.7). Para um stamp, quem o segura é uma imagem que pode
  estar ampliada ou rodada, e uma distância medida no quadro aplicada lá
  sai multiplicada pela escala dela. Desfazer o arrastar de um stamp numa
  imagem ampliada 3× recuava-o 3× mais do que tinha andado, e podia
  mandá-lo para fora do ecrã, onde parecia apagado. Aumentar pelo canto
  fazia-o escorregar, e alinhar stamps em linha atirava-os para longe.
  Mover, aumentar, rodar e alinhar convertem agora a distância para quem
  segura o elemento (`move_on_board` em `commands.py`, `with_anchor` em
  `selection.py`, `ArrangeItems`), como o encaixe já fazia.
- **Os comandos guardam o ficheiro de atalhos do computador.** São criados
  quando o programa é importado, antes de qualquer teste, e cada um abre
  logo o `KeyboardSettings.ini` de verdade. Um teste que mudava um atalho
  mudava-o neste PC: em dezembro de 2026 três atalhos (Ctrl+T entre eles)
  foram trocados assim, e repostos à mão. O `kbsettings` de `tests/conftest.py` aponta agora todos os
  comandos para o ficheiro do teste enquanto ele corre.
- **A letra de uma nota está em cada pedaço de texto, não na nota**
  (18.6). Uma nota aberta de um ficheiro tem "Segoe UI" escrito em cada
  pedaço (o `setHtml` do Qt põe lá o que vem no `<body>`), por isso mudar
  a letra da nota (`setDefaultFont`) não muda nada do que se vê. Para
  desenhar as notas noutra letra é preciso mudar pedaço a pedaço,
  incluindo o formato de cada linha, que é tudo o que uma linha vazia
  tem.
- **Uma letra que o computador não tem é desenhada em Tahoma**, e não na
  letra do programa. Para saber em que letra um texto aparece mesmo,
  pergunta-se ao `QFontInfo`, e não ao nome que o texto traz.
- **O tamanho de uma linha vazia está noutro sítio** (18.5). O Qt guarda o
  formato de uma linha vazia no separador do parágrafo, não em letras: os
  "runs" de `text_runs` não o apanham, e um `mergeCharFormat` que começa no
  início da linha vazia também não. Muda-se com `mergeBlockCharFormat`, e
  lê-se com `QTextCursor(block).charFormat()`.
- **O duplo clique do QTest não larga o botão** (18.5). `QTest.mouseDClick`
  envia carregar, largar e duplo clique, sem o último largar que o rato real
  dá. A nota fica agarrada ao rato, e o clique seguinte vai para ela: parece
  que duplo clique noutra nota a escolhe junto com a primeira. Em sondas,
  juntar um `mouseRelease` a seguir.
- **O Qt mexe o quadro para mostrar o cursor de uma nota afixada** (18.4).
  O `QGraphicsTextItem` traz o cursor para a vista calculando onde ele está
  como se a nota estivesse no quadro, ao zoom do quadro. Numa nota afixada
  isso está errado, e com o topo da nota fora da janela (separador com
  scroll) o quadro deslizava a cada tecla. A nota segue a janela, por isso
  mexer o quadro nunca a aproxima. Enquanto se escreve numa nota afixada,
  `sceneEvent` põe as barras do quadro de volta onde estavam
  (`board_kept_still`); quem acompanha o cursor é o separador. A 100% o
  cálculo do Qt acerta, por isso o teste corre a 25% e a 400%.
- **Abrir imagens em vários fios de execução ao mesmo tempo** (17.5). Um quadro
  com PDFs entre as imagens encravava de vez ao abrir, desde a 16.8, onde
  calhava o primeiro PDF (28% no BVR001). O Qt tem uma chave partilhada por
  todos os leitores de imagem, que guarda enquanto descobre o que é a imagem, e
  nesse meio lê do buffer; e um buffer feito em Python precisa de Python de
  volta sempre que o Qt lê dele. O Python fica preso a quem está a perguntar
  alguma coisa ao Qt, e é largado durante `read()`. Os PDFs eram os únicos a
  deixar a descoberta para o `read()`: um fio com a chave à espera do Python,
  outro com o Python à espera da chave. Por isso, em `imagecache.py`: **um
  leitor pergunta sempre o tamanho antes de ler**, e **um PDF só se toca com
  `PDF_LOCK`**, porque o leitor de PDF do Qt tem outra chave igual. O teste
  (`tests/test_pdf_threads.py`) corre noutro processo, com limite de tempo.
  Testar uma coisa nova que fica no ficheiro inclui voltar a abrir o quadro
  real depois de a pôr lá: com um PDF sozinho nunca encravava.
- **Os controlos de música do Windows nunca respondem à linha principal.**
  O Qt prepara a linha da janela de uma maneira (STA) em que as respostas
  do `winrt` só chegam pela fila de mensagens, que ninguém lê enquanto se
  espera por elas: o programa fica parado para sempre. Por isso tudo o que
  é do `winrt` vive e morre na linha à parte (`nowplaying.Asker`), que é
  preparada da outra maneira antes de mais nada; e é largado lá dentro ao
  parar (`WindowsMedia.close`) -- largado noutra linha, o Windows recusa
  (erro 0x8001010E).
- **Caminhos compridos demais impedem o `winrt` de carregar** ("O nome de
  ficheiro ou a extensão é demasiado longo"): passou dos 260 caracteres
  numa pasta temporária funda. Instalado (`%LOCALAPPDATA%\Programs\
  Blackboard`) ou descompactado em Downloads fica muito abaixo; se
  acontecer, o leitor só diz que não está disponível.
- **As barras de botões ficam por cima de tudo o que flutua sobre o
  quadro.** As etiquetas das notas afixadas minimizadas eram postas por
  cima em cada frame, e tapavam a barra da nota em edição. Agora cada coisa
  que flutua só é posta por cima no momento em que aparece, com as barras
  de volta por cima dela (`BeeGraphicsView.bring_into_sight`). Reordenar
  em cada frame custava um décimo do tempo de deslocar o quadro.
- **O traço de uma lista, e a caixa e o número de uma tarefa, copiam o
  aspeto da primeira letra da linha -- menos a cor de uma letra com
  destaque.** Essa cor é escolhida para se ler sobre o destaque (preta sobre
  amarelo ou laranja), e o traço fica ao lado do destaque, em cima da nota:
  saía preto sobre uma nota preta. Aí leva a cor que o texto tem sobre a
  nota (`BeeTextItem.marker_look`).
- **Um ficheiro largado no quadro pode não durar mais do que o próprio
  arrastar.** A miniatura que o Mac mostra depois de um screenshot é um
  ficheiro numa pasta temporária, apagado mal é largado em algum sítio; as
  imagens eram lidas um instante depois, em segundo plano, e já lá não
  estava ("1 image could not be opened"). Os ficheiros largados são abertos
  no próprio momento e ficam seguros até serem lidos (`fileio.held_open`):
  um ficheiro aberto continua legível depois de apagado. Cada ficheiro é
  lido uma só vez, para a imagem e para a orientação.
- **O programa fechava-se sozinho, sem erro, ao escolher um elemento depois
  de abrir outro quadro na mesma janela**, se o painel de camadas tivesse
  sido usado. Cada linha do painel guarda o elemento que representa, e
  pedir a uma linha um elemento que já não existe termina o programa na
  hora. O painel larga tudo antes de o quadro ser limpo
  (`LayersTree.forget_items`, chamado em `clear_scene`). Qualquer coisa que
  guarde elementos do quadro tem de os largar aí.
- **No Mac, um quadro aberto com duplo clique substituía o que estava
  aberto sem perguntar nada.** O Mac entrega o ficheiro à janela que já
  existe, em vez de abrir outra como o Windows. Passa pelo mesmo caminho
  de "abrir outro quadro", que pergunta primeiro (`open_from_outside`).
- **No Mac, o que vem na linha de comandos é entregue ao programa como
  ficheiro a abrir.** Os testes automáticos param lá por isso logo no
  primeiro que usa uma janela, num aviso de "ficheiro inválido", mesmo sem
  dar um caminho ao `pytest`. Ainda não correm no Mac; o guião de usos
  principais faz as vezes deles.
- **No Mac, a janela "Loading images" ficava presa** por cima de um quadro
  que deixava de responder (12.5 e 12.6). O Mac mostra um diálogo modal à
  sua janela como uma "folha" que desce da barra de título; uma imagem só
  é carregada antes de a folha acabar de descer, e fechar a folha tão cedo
  deixava o Qt à espera para sempre (3 em 4 tentativas no Mac do GitHub).
  No Mac o diálogo é modal à aplicação inteira, que é uma janela normal
  (`BeeProgressDialog.modality`): 16 em 16.
- **Um erro ao ler uma imagem não pode deixar o carregamento a meio.** O
  carregamento corre à parte e só avisa quando acaba; um erro inesperado
  deixava o diálogo aberto para sempre, e o programa tomava-o por motivo
  para fechar (perguntava se queria gravar). Agora a imagem com erro entra
  na lista das que não abriram e as outras continuam
  (`fileio.load_images`).
- **Só um JPEG diz para que lado está virado.** A biblioteca que lê essa
  informação, dada um PNG, procura no meio da imagem os dois bytes que num
  JPEG a anunciam, acaba por encontrá-los num ficheiro grande e lê o que
  vem a seguir como se fizesse sentido. Só lhe são dados JPEG
  (`fileio.image.exif_rotated_image`).
- **No Mac, uma nota de 9 pontos saía com três quartos do tamanho**, dentro
  de uma caixa da largura de sempre, e todas as linhas quebravam noutro
  sítio. Dizer ao Qt só "96 por polegada" (`QT_FONT_DPI`) não chega: no Mac
  ele aumenta a janela inteira um terço. É preciso dizer-lhe também para não
  dimensionar pelo ecrã (`QT_ENABLE_HIGHDPI_SCALING=0`). Ver
  `measure_text_as_windows_does`.
- **Uma letra diz a altura das suas linhas em dois sítios**, e o Windows lê
  um e o Mac o outro. Na Selawik não coincidem (1,33 e 1,2 vezes o tamanho
  da letra), por isso a cópia que vai no programa foi acertada.
- **O que se escrevia numa nota de largura fixa não aparecia** enquanto se
  escrevia (11.6 a 12.3; notas afixadas incluídas). Depois de cada letra o Qt
  pede para redesenhar "tudo daqui para a frente", com um retângulo de dois
  mil milhões de largura, e esse tamanho não cabe no desenho guardado do
  elemento: nada era redesenhado. A nota pede agora para ser redesenhada
  inteira (`BeeTextItem.draw_afresh`, 12.4).
- **Elementos maiores que a janela** guardados desenhados ficavam deslocados
  quando mudavam de tamanho para cima ou para a esquerda (12.2). Resolvido em
  `SelectableMixin.prepareGeometryChange`.
- **Largar o rato com Shift ou Ctrl** não deixava o Qt esquecer o arrasto, e
  o elemento arrastado a seguir saltava para o canto (12.1). Em
  `SelectableMixin.mouseReleaseEvent`.
- As definições do Qt (QSettings) **não** seguem a variável APPDATA: os
  scripts de teste usam `QSettings.setPath`.
- Testes que copiam para a área de transferência falham se outro programa a
  estiver a usar; repetir, não contornar.
- O caminho do repositório tem espaços: se o PyInstaller falhar, é a primeira
  suspeita.
- Um ambiente `.venv` copiado de outro PC não funciona; refaz-se.
- **Texto desenhado ao tamanho do ecrã não pode decidir onde quebra a
  linha** (14.4): as letras não crescem exatamente em proporção com o zoom
  (o ecrã acerta-as aos píxeis), e uma descrição passava de 4 para 5 ou 6
  linhas ao afastar, saindo da faixa. As quebras vêm de
  `BeePixmapItem.caption_breaks`, ao tamanho da descrição, e o desenho usa
  essas mesmas quebras (`QTextLine.setNumColumns`).
- **Os dicionários são uns dois milhões de pequenos objetos** do Python. O
  coletor de lixo do Python percorre de vez em quando tudo o que existe, e
  com eles lá dentro parava a janela um quarto de segundo de cada vez. São
  lidos com o coletor desligado e postos de lado com `gc.freeze()` (13.3).
- **Pedir sugestões a três dicionários leva até meio segundo.** São
  calculadas em segundo plano assim que uma palavra fica sublinhada, para o
  clique direito abrir logo (13.3).
- **Um clique que o elemento responde sozinho** (abrir um endereço com
  Ctrl+clique, marcar uma tarefa, abrir a faixa das concluídas) não chega à
  parte que arrasta. Mexer o rato antes de o largar fazia-a procurar onde o
  arrasto começou, e o erro fechava o Blackboard (13.6). Esses cliques
  marcam `press_answered`, que `SelectableMixin` respeita até se largar o
  rato; cada clique novo limpa-o, porque o largar pode ir para o browser.
- **Descarregar com a rede do Qt, não a do Python** (13.8): o Python
  empacotado para Mac muitas vezes não tem a lista de certificados e recusa
  todos os sites https; o Qt usa a do próprio sistema, no Windows e no Mac.
- **Os dicionários são lidos fora da janela mas postos em uso dentro dela**
  (`take_up_loaded`), para nenhuma pergunta apanhar meio dicionário velho e
  meio novo ao mudar de língua. Os antigos não são entregues ao coletor de
  lixo: quase tudo neles se liberta sozinho, e procurar o resto parava a
  janela 0,7 s (13.4).
