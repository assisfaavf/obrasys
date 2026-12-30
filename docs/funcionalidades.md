# Funcionalidades do Obrasys

Este documento registra as features implementadas no sistema e deve ser atualizado a cada nova feature.

## Inicio e navegacao

- O painel inicial da acesso a obras, relatorios de estoque e administracao.
- Usuarios da equipe veem atalhos para medicoes e diarios das obras cadastradas.
- O atalho do Windows abre o painel inicial em uma janela propria.

## Estoque Core

- **Obra → Estoque da obra** reúne recebimentos, saídas, movimentações avulsas, regras da integração e o **Relatório de Estoque** da obra. O relatório geral continua disponível.
- Movimentações avulsas incluem entradas, saídas, ajustes e transferências. Transferências entre catálogos separados usam o cadastro equivalente na mesma unidade de estoque e atualizam os dois almoxarifados em uma transação.
- Cadastro de materiais com codigo, nome, marca e unidade padrao.
- Cadastro de locais de estoque central e de estoque por obra.
- Controle de saldo por material e local.
- Movimentacoes de entrada, saida, ajustes e transferencia entre locais.
- No admin de movimentacoes, o sistema mostra a quantidade disponivel no local e a quantidade apos a movimentacao.
- Importacao de transferencias por planilha CSV/XLSX entre locais de estoque.
- Conferencia dos itens antes de confirmar a transferencia importada.
- Identificacao de materiais por codigo, descricao normalizada ou alias.
- Validacao de saldo na origem antes e durante a confirmacao.
- Confirmacao atomica da transferencia, usando movimentacao `TRANSFER`.
- Transferencia rapida de um unico material a partir da tela de saldos.

## Estoque em Medicoes

- A partir da ativação do almoxarifado na obra, lançar ou alterar um item de medição aplica automaticamente a diferença ao estoque. Por padrão, um vínculo único de material e unidade representa consumo. É possível configurar por item da EAP consumo, entrada ou item sem movimentação, com fator de unidade quando houver.
- A integração mantém a quantidade anterior das medições existentes como base de corte. Ela movimenta as alterações posteriores e deixa pendentes os vínculos ambíguos, unidades sem regra e casos de saldo insuficiente. As pendências aparecem no estoque da obra, onde podem ser conciliadas e reprocessadas.
- Quando uma saída física existente é vinculada à medição, a integração concilia a parcela já movimentada. O cancelamento ou a exclusão estorna a parcela automática, preservando as saídas avulsas.

### Saídas físicas por aplicação

- Em **Estoque → Saídas por aplicação**, use um almoxarifado de obra com a opção **Saídas por aplicação habilitadas**. Registre apartamento ou área comum, disciplina, data, responsável e materiais. O ambiente usa os ambientes cadastrados da obra.
- O rascunho não altera saldo. Na conferência, informe a quantidade entregue. Uma saída parcial conserva a diferença pendente. Cada item confirmado gera um único débito. Uma entrega complementar pode ser registrada como uma nova aplicação.
- Em **Medição → Saídas de estoque**, selecione o histórico da linha e vincule um item de uma saída confirmada. Para partir da medição, prepare uma saída pelo mesmo fluxo do almoxarifado. O sistema mostra saídas disponíveis para o local e a disciplina antes do novo registro.
- A quantidade física disponível e a quantidade de cada histórico limitam os vínculos. Unidades diferentes exigem quantidade medida e justificativa. Reabrir a medição mantém o vínculo para revisão. Desvincular ou cancelar libera a quantidade para outra aplicação, sem estornar o movimento.
- A devolução é registrada na saída e repõe apenas a quantidade devolvida. Se parte da saída estiver vinculada, primeiro reconcilie o vínculo correspondente.
- A ativação é por almoxarifado e vem desabilitada. A integração antiga permanece disponível fora do piloto. Uma baixa legada única, ativa e sem estorno pode ser vinculada à aplicação sem gerar outro débito. Casos com múltiplas baixas, estorno ou consumo parcial exigem conciliação.

### Fluxo legado

- Fora do fluxo principal da branch MVP.
- A baixa automatica por medicao fica preservada apenas na branch `archive/estoque-features-avancadas`.
- O admin da medicao nao exibe materiais aplicados de estoque na branch MVP.

## Medicoes

- Cadastro individual de linhas contratadas preservado.
- Cadastro em lote de materiais aplicados pela tela da medicao.
- No lote, localizacao, data de aplicacao e notas sao preenchidos uma vez e aplicados a todos os itens.
- Cada item do lote recebe sua propria quantidade e gera um registro separado.
- O lote reaproveita o mesmo fluxo de criacao das linhas contratadas individuais, incluindo historico, consolidacao com linha existente e recalculo de materiais adicionais.
- Itens duplicados no mesmo envio em lote sao bloqueados para evitar soma silenciosa dentro do formulario.
- Ambientes predefinidos por obra permitem cadastrar disciplinas e materiais padrao com quantidades.
- Os materiais padrao de uma disciplina sao salvos em conjunto, e itens que nao fazem mais parte do padrao sao excluidos da disciplina.
- A ordem dos materiais padrao e numerada automaticamente a partir de 1 e pode ser reorganizada por arraste na lista da disciplina.
- A medicao pode adicionar materiais por ambiente, carregando uma copia editavel dos materiais padrao.
- A aplicacao por ambiente preserva localizacao, referencia da aplicacao, data e notas como campos compartilhados.
- Materiais removidos ou extras na aplicacao nao alteram o ambiente predefinido original.
- Linhas de medicao com o mesmo item e local sao consolidadas; a referencia da aplicacao fica registrada nos historicos de adicoes.
- Em medicoes `DRAFT`, e possivel **Importar materiais do RDO** selecionando um intervalo de datas: o sistema agrupa os apontamentos elegiveis por item da EAP e localizacao, exibe o saldo contratual disponivel (destacando excedentes e apontamentos pendentes de validacao no RDO), importa via consolidacao de linhas com integracao de estoque e registra rastreabilidade (`source_rdo_entry`) impedindo reimportacao duplicada.
- Seletores de itens da EAP e materiais (medicao individual, lote, ambiente predefinido, RDO e recebimento sem nota) contam com busca assincrona paginada (`/api/search/budget-items/` e `/api/search/materials/`) com navegacao por teclado e fallback nativo.
- Cada medicao suporta **Data de vencimento (`due_date`)** com transicao automatica para o status financeiro `OVERDUE` (vencido) quando o vencimento e ultrapassado com saldo em aberto, alem da tela dedicada **Contas a Receber** (`/receivables/`) filtravel por cliente, obra, status financeiro e vencimento.
- Medicoes finalizadas contam com download de **Boletim PDF timbrado** (`POST /measurements/<id>/export/pdf`, em orientacao Paisagem ou Retrato). A atualizacao do **Sienge Mestre** da obra e executada sob demanda na pagina da obra (com indicador de atualizado/desatualizado), mantendo a finalizacao da medicao instantanea. O comando `python manage.py cleanup_exports` limpa arquivos antigos de `assets/exports/` preservando as versoes mais recentes.

## Carga Inicial de Materiais e Estoque

- Importacao inicial de materiais por CSV e XLSX pelo Django Admin.
- Cadastro de todos os materiais da planilha, mesmo com estoque zero.
- Atualizacao cuidadosa de materiais existentes por codigo ou descricao normalizada.
- Cadastro de categoria, subcategoria, tipo, marca e unidade padrao do material.
- Previa de itens antes da confirmacao, com status e acao prevista.
- Criacao de movimentacoes `ENTRADA_INICIAL` somente para quantidades maiores que zero.
- Atualizacao do saldo do estoque central exclusivamente via movimentacao.
- Bloqueio de confirmacao duplicada do mesmo lote.
- Suporte a linhas ignoradas para cabecalhos duplicados, observacoes ou totais.

## Importacao de Pedidos para Estoque

### Recebimento de materiais

- Acesse **Estoque > Receber materiais** com um usuario da equipe que tenha permissao para adicionar movimentacoes de estoque.
- Em **Importar XML da NF-e**, selecione o destino, a data do recebimento e envie o XML completo com protocolo de autorizacao de producao. O importador processa um documento por vez, ate 2 MB e 200 itens. A leitura e local e nao consulta a SEFAZ nem verifica assinatura digital ou cancelamentos posteriores.
- Em **Registrar entrada sem nota**, informe a origem, o motivo e os materiais recebidos. Para material que saiu de outro local controlado pelo Obrasys, use uma transferencia. Cada formulario aceita ate 50 itens.
- Na conferencia, revise o destino e vincule cada linha ao material de estoque. A sugestao reaproveita o codigo do fornecedor associado em recebimentos anteriores, aliases e descricoes sem ambiguidade.
- A carga `import_receiving_references` permite simular e gravar um catálogo conferido, vínculos de documento e código do fornecedor por obra e equivalências de unidade 1:1. Cada vínculo guarda a NF-e ou o orçamento aprovado e o item de referência. Divergências com outro vínculo do mesmo fornecedor e código ficam em conferência. A carga não cria recebimentos nem movimenta saldos.
- Na conferência da NF-e pela obra, marque **Distribuir entre almoxarifados** para escolher um destino por item. Os itens sem indicação específica entram no almoxarifado padrão. O comprovante da mesma nota mostra o destino de cada item distribuído.
- Equivalentes com descricoes em outra ordem, variacoes de espacos ou marca conhecida podem vir pre-selecionados. Quando houver ambiguidade, use a busca por codigo ou descricao para escolher o material. A busca tambem esta disponivel na entrada sem nota.
- Em ambos os fluxos, a busca e a conferencia aceitam somente materiais do catalogo do destino. Locais da mesma obra usam o mesmo catalogo; o estoque central usa os materiais sem obra vinculada. Os cadastros `PAL-MAT-*` existentes sao vinculados ao Condominio Palatium pela migracao, sem alterar saldos. O campo **Projeto** do cadastro de materiais permite organizar os demais catalogos.
- Se o material nao estiver na lista, abra **Cadastrar novo material no destino** no item, informe a descricao e selecione a unidade de estoque. Na entrada sem nota, informe tambem a unidade e a quantidade recebidas. Essa opcao exige permissao para adicionar materiais e so cria o cadastro e a movimentacao ao confirmar a conferencia.
- Para converter unidades, informe a quantidade final conferida ou o fator multiplicador. Exemplo: 2 barras de 6 m com fator 6 geram 12 m. Para uma nota em kg com barras contadas, informe a contagem daquela entrega na unidade do material (varas ou metros). Conversoes, divergencias e arredondamento exigem justificativa.
- Regras fixas de NF-e podem ser cadastradas no Django Admin em **Conversões de unidade no recebimento**. Cada regra tem material, unidade de origem, unidade atual do estoque, fator e justificativa. A conferência mostra a regra do material selecionado e a usa quando os campos de quantidade e fator ficam vazios. Uma quantidade ou um fator manual tem prioridade e exige a justificativa do ajuste. A confirmação registra o fator aplicado. Uma regra alterada durante a conferência deve ser revista.
- O comando `python manage.py seed_receipt_unit_conversions --project-id ID` mostra uma prévia das equivalências 1:1 aprendidas das NF-e confirmadas na obra. Acrescente `--apply` para gravar as regras, sem alterar os saldos ou substituir regras existentes. Históricos com quantidade divergente e conversões de peso para varas ficam fora da carga.
- A conferência também sugere conversões pelo histórico, cruzando o documento do fornecedor, o código comercial, o material da obra e as unidades de origem e de estoque. Ela reaproveita fatores explícitos coerentes, equivalências 1:1 conhecidas ou o mesmo fator observado em pelo menos duas NF-e com quantidades comerciais diferentes. Uma regra cadastrada ativa tem prioridade. A confirmação registra a NF-e e o item usados como evidência da sugestão.
- A identificação de materiais também busca descrições e unidades equivalentes de NF-e confirmadas no mesmo catálogo, mesmo quando o fornecedor ou o código comercial mudou. O comando `python manage.py import_material_eap_references de-para.csv --project-id ID` mostra os vínculos da aba **DE_PARA_EAP** com um material técnico único no catálogo da obra. Use um CSV UTF-8 com os cabeçalhos originais. Acrescente `--apply` para gravar os vínculos. Divergências entre os candidatos seguem para conferência e a carga não cria movimentações.
- Quando houver registros divergentes ou conversão entre peso e outra unidade, o histórico ajuda a contextualizar e a quantidade desta entrega continua em conferência. Recebimentos feitos com fatores sugeridos pelo próprio sistema ficam fora das evidências de novos fatores.
- No cadastro de um novo material pelo recebimento, é possível informar o tipo, a categoria e a marca. A classificação fica no catálogo da obra e aparece na busca de materiais e no recebimento confirmado.
- É possível salvar uma conferência parcial da NF-e como **rascunho** (`Salvar rascunho`), preservando destino, distribuição por almoxarifado, materiais vinculados, dados de novo material, quantidades, fatores e justificativas sem gerar movimentações de estoque até a confirmação definitiva.
- Quando o XML da NF-e traz o preço unitário (`vUnCom` ou `vProd/qCom`), a tela de conferência exibe o **último preço unitário pago** (já convertido para a unidade de estoque) e a **variação percentual (%)** em relação à compra confirmada anterior do mesmo material, atualizando dinamicamente ao trocar o material ou o fator de conversão.
- A confirmacao atualiza todos os saldos em uma transacao. O sistema guarda a unidade e quantidade originais, o material e a quantidade confirmados, o usuario e a movimentacao. O XML original (quando anexado) e o **PDF da NF-e no padrão DANFE SEFAZ** (com canhoto destacável, código de barras Code-128C da chave de acesso, quadro completo de cálculo do imposto, transportador/volumes, tabela detalhada de produtos com tributos por item e dados adicionais) ficam disponiveis para download na lista de recebimentos e na tela de conferencia/comprovante; quando o recebimento veio de planilha sem XML, o PDF e gerado como espelho a partir dos dados cadastrados.
- A chave de acesso bloqueia nova importacao da mesma nota em qualquer local, inclusive enquanto a primeira esta pendente. O reenvio de um formulario sem nota ou da confirmacao tambem nao duplica a movimentacao. A primeira versao confirma a nota inteira em um unico destino.
- Depois de atualizar o codigo, reconstrua a imagem Docker para instalar `defusedxml` e aplique as migracoes antes de usar a tela.

### Entrada por planilha

- Importacao de pedidos de compra por CSV e XLSX pelo Django Admin.
- Conferencia dos itens antes da confirmacao da entrada em estoque.
- Associacao automatica de itens importados a materiais por codigo, descricao normalizada ou alias.
- Cadastro de aliases para reconhecer descricoes de fornecedores.
- Marcacao de itens pendentes quando material, unidade ou quantidade precisam de revisao.
- Registro de marca, fornecedor da linha, valor unitario e valor total quando esses dados vierem na planilha.
- Contadores de linhas, itens validos, itens com pendencia e movimentacoes criadas no lote importado.
- Confirmacao da importacao gerando movimentacoes `PURCHASE_IN`.
- Entrada em estoque central ou estoque de obra, conforme local selecionado.
- Bloqueio de confirmacao duplicada do mesmo pedido importado.
- Confirmacao atomica: se uma linha falhar, nenhuma entrada parcial e mantida.

## Relatorios Simples de Estoque

- Paginas internas protegidas por usuario staff para consulta de estoque.
- Relatorio de saldo por local usando `Stock balances` como fonte.
- Relatorio de saldo por material, com total filtrado por material/local.
- Exibição de **preço atual** (último preço unitário pago na unidade de estoque) e **variação %** nas telas de saldo do estoque da obra e nos relatórios de saldo.
- Aba dedicada de **Histórico de Preços** (na obra e nos relatórios globais), filtrável por material e fornecedor, com tela individual por material exibindo KPIs (menor/maior/médio/variação acumulada) e linha do tempo completa de compras com datas, fornecedores, NF-e e variação % entre compras.
- Matriz simples de saldos com materiais nas linhas e locais nas colunas.
- Extrato de movimentacoes usando `Stock movements` como fonte.
- Filtros por local, material, categoria, subcategoria, marca, periodo, usuario e tipo de movimentacao conforme o relatorio.
- Links para abrir material, local, saldo e movimentacao no Django Admin.
- Os relatorios sao somente leitura e nao alteram saldos nem criam movimentacoes.

## Features Avancadas Arquivadas

- Requisicoes de materiais, sugestoes de atendimento e processamento automatico ficam fora da branch MVP.
- Alertas de estoque baixo, falta real por medicao e pedido por alerta ficam fora da branch MVP.
- O codigo historico pode permanecer no banco/modelos para compatibilidade, mas nao aparece no admin principal.
- As features avancadas foram preservadas na branch `archive/estoque-features-avancadas`.
