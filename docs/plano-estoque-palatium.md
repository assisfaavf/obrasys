# Plano de implementação do estoque no Obrasys

## Regras do fluxo

O piloto será o Condomínio Palatium. O cadastro do material da obra define o nome e a unidade de estoque. A nota conserva a descrição, o código, a unidade e a quantidade comerciais originais. A aplicação física dá baixa quando confirmada. A medição pode solicitar essa confirmação na própria tela ou vincular uma aplicação já confirmada.

## Etapas

| Etapa | O que implementar | O que reaproveitar | Critério de aceite |
| --- | --- | --- | --- |
| 0. Diagnóstico e corte do histórico | Gerar prévia por obra e almoxarifado com as chaves fiscais, materiais, movimentos e aplicações já registrados. Definir data de corte, conferir o saldo de abertura e listar pendências. Aplicar o piloto apenas aos locais do Palatium selecionados. | Catálogo da obra, carga inicial, extrato, saldos, leiaute das planilhas e auditoria local dos recebimentos. | Cada registro histórico tem destino definido e a carga de referências deixa o saldo intacto. A comparação entre base e saldo está disponível antes da ativação. |
| 1. Recebimento e regras de materiais | Completar o recebimento XML com de-para confirmado por fornecedor e código de produto, conversões fixas versionadas, revisão de ambiguidade e quantidade física por entrega. Exibir lado a lado o original, o material do projeto e o resultado da conversão. | `StockReceipt`, `StockReceiptItem`, `MaterialAlias`, catálogo por obra, busca de material e confirmação transacional do recebimento. O histórico de itens confirmados já ajuda a sugerir o material. | As 177 linhas históricas são reproduzidas em prévia com os destinos da auditoria. Reimportar nota ou reaplicar a carga de regras tem efeito zero no saldo. Uma nota nova só gera movimentos ao confirmar. |
| 2. Saídas e aplicações | Criar uma saída por aplicação, com itens, almoxarifado de origem, apartamento ou área comum, ambiente, disciplina, data e responsável. Permitir lançamento pelo estoque e pela medição com o mesmo serviço de confirmação. Registrar quantidade pendente de conferência e devolução física. | `StockBalance`, `StockMovement`, `register_stock_movement`, locais da obra, ambientes e disciplinas cadastrados. | A mesma aplicação confirmada pelos dois pontos de entrada gera um único débito por item. Reenvio, concorrência, falta de saldo e devolução passam pelos testes da integração. |
| 3. Vínculo com medições e transição do legado | Adicionar as ações **Vincular saída existente** e **Registrar aplicação e vincular**. Relacionar a quantidade física aos históricos das linhas e tratar separadamente os consumos legados. Ativar as etapas 2 e 3 juntas para cada obra do piloto. | Formulários em lote e por ambiente, `MeasurementLineHistory`, locais da obra, referência e data de aplicação. Usar `MeasurementStockConsumption` para identificar o histórico, seus débitos e estornos. | Vincular, finalizar, rejeitar, reabrir e desvincular uma medição preserva o estoque quando a aplicação física continua válida. Um movimento legado reconhecido é reutilizado. |
| 4. Inventário e batimento | Abrir sessão por almoxarifado com data de corte, importar ou digitar contagens, vincular descrições de campo ao catálogo, agrupar contagens repetidas e aprovar divergências. Distinguir material sem cadastro, origem a confirmar e item fora de nota. | Saldos, extrato e movimentos de ajuste positivo e negativo. Usar `Contagem 27 11 2026`, `CONTAGEM_FISICA` e `BATIMENTO` como referência de colunas e revisão. | A prévia compara o contado com o saldo da data de corte. A aprovação gera só a diferença validada, em transação. Uma segunda aprovação do mesmo item tem efeito zero no saldo. |
| 5. Consumo por apartamento | Gerar as visões **Saída por apartamento** e **Média por apartamento** com filtros de disciplina, tipo de unidade, período e etapa. Exibir os apartamentos que compõem a média. | Saídas confirmadas, locais da obra, ambientes e disciplinas, com os relatórios atuais como ponto de navegação. | A soma do relatório fecha com as saídas líquidas de devoluções. Áreas comuns têm visão própria. Apartamento com execução em aberto fica identificado. Zero confirmado entra na média segundo o recorte escolhido. |
| 6. Apartamento-tipo e compras | Versionar a lista técnica por tipo de apartamento. Multiplicar o quantitativo pelo número de unidades a executar e confrontar com o saldo disponível da obra. Gerar lista de necessidades com quantidade, unidade e vínculo ao item de projeto. | Materiais padrão por ambiente e disciplina, catálogo de estoque e de-para EAP. Usar `1 apt tipo` como referência para o cálculo e a apresentação. | Exemplo da planilha reproduzido: 20 por apartamento × 6, com saldo disponível de 43, resulta em 77 a comprar. Valor sem correspondência de estoque aparece como pendência de cadastro. |
| 7. Painel e fechamento do piloto | Ampliar saldos e extrato com saldo baixo, consumo por local, pendências, inventários em aberto e necessidades. Incluir valor de estoque e consumo depois de aprovar o critério de custo e persistir os valores das entradas. | Relatórios de saldo por material e local, matriz e extrato de movimentações. Aproveitar os valores comerciais do XML e as rotinas da importação por planilha que já registram preço. | Indicadores fecham com o extrato em cada almoxarifado. Os totais em reais seguem o critério de custo configurado e permitem rastrear os recebimentos. |

## Uma baixa física para cada item aplicado

1. Criar um registro de saída e itens por aplicação física. Cada item confirmado referencia de forma única o débito em `StockMovement`. Guardar identificador persistente para reenvios e, ao iniciar pela medição, a referência à aplicação solicitada. A confirmação bloqueia a linha e o saldo no banco e retorna o mesmo resultado em uma repetição.
2. Quando o almoxarifado já deu baixa, a medição seleciona essa saída. O vínculo guarda quanto daquela saída foi atribuído ao histórico de uma linha de medição. Uma saída pode ser distribuída entre históricos quando há aplicação comprovada em mais de uma linha. Restringir a soma dos vínculos ao saldo físico disponível para atribuição e validar obra, material e unidade. Quando a unidade contratual for diferente, registrar também o critério da correspondência.
3. Quando a aplicação começa na medição, o formulário reaproveita local, ambiente e disciplina e abre a confirmação no mesmo serviço de saídas. Antes de criar outra saída, mostrar as aplicações compatíveis que ainda podem ser vinculadas. A presença do mesmo material, quantidade e local é um indício para revisão. O registro da aplicação é a identificação da baixa.
4. Alterar ou rejeitar a medição ajusta os vínculos. O lançamento físico só muda por correção ou devolução aprovada no estoque. Uma devolução parcial referencia a saída original e é limitada ao saldo efetivamente entregue. Quantidades que já estiverem atribuídas a medições precisam de reconciliação antes de confirmar a devolução.
5. Tratar o legado antes do corte. Hoje `MeasurementMaterial.save(sync_stock=True)` pode lançar consumo em rascunho. Reabertura, rejeição, cancelamento e exclusão da medição alcançam rotinas legadas de estorno. Identificar os débitos e estornos históricos pelo extrato líquido e reutilizar seus movimentos quando houver vínculo comprovado. Para as novas aplicações da obra habilitada, direcionar a baixa ao serviço de saídas e restringir os ganchos antigos aos consumos que ainda pertencem ao fluxo legado. Preservar os registros de origem e listar casos sem origem clara para conferência.

Exemplo de aceite: sair **10 UN** no estoque e medir **6 UN** de uma aplicação já registrada deixa **4 UN** disponíveis para atribuição a outra linha compatível. O saldo já foi reduzido em 10. Reabrir a medição libera ou revisa o vínculo conforme o fluxo, com efeito zero no estoque. Confirmar a devolução física de 2 UN registra uma entrada de 2 e reduz a quantidade líquida da saída para 8.

## Base de nomenclaturas do Palatium

Cruzei a aba `Itens`, a aba `1_ENTRADAS` da cópia local e a auditoria de recebimentos registrada no workspace. As **24 notas e 177 itens** fecharam em unidade e quantidade após aplicar as equivalências abaixo. A auditoria registra **157 pares distintos de documento do fornecedor e código de produto**, cada um ligado a um único material nesse recorte. Em **123 linhas**, o nome histórico no catálogo difere, como texto, da descrição fiscal original. Em **54**, o texto é igual. O diagnóstico usa as cópias de 23/11/2026 e a auditoria local. O estado do banco em uso precisa ser conferido na etapa 0.

### Carregar referências sem movimentar estoque

- Cruzar as notas pela chave de acesso e o item pela sequência fiscal. Para conferir a aba de entradas, usar número da nota, fornecedor, descrição, unidade e quantidade, exigindo correspondência única. Preservar códigos com zeros à esquerda, como `001160`.
- Reusar o material confirmado na auditoria e guardar o vínculo por obra, documento do fornecedor e código do produto, com evidência da nota e do item. Quando houver vários códigos comerciais para o mesmo material, manter cada código como uma referência própria. Em ambiente com os recebimentos já confirmados, usar esses registros como primeira fonte e preencher apenas referências ausentes.
- Usar `DE_PARA_EAP` para ligar o nome do projeto e seus códigos de EAP ao material de estoque. A mesma peça pode atender várias EAPs. Se ainda houver dúvida entre linhas de projeto, registrar a pendência sem alterar o vínculo fiscal já comprovado.
- Priorizar código de fornecedor confirmado, alias validado e equivalência técnica única, nessa ordem. Exibir candidatos para revisão quando diâmetro, espessura, comprimento, série, rosca ou composição divergir. Preservar as referências de itens cadastrados com o próprio nome fiscal até haver vínculo de projeto confirmado.
- A NF-e 23355 tem item `0` no extrato e item `1` na auditoria, que registra a origem dessa correção. Preservar as duas referências no histórico e tratar o caso na revisão de documentos vinculados. O importador de XML novo continua exigindo sequência válida.

### Exemplos conferidos

| NF-e / item | Código do fornecedor | Descrição na nota | Material no Obrasys | Entrada histórica |
| --- | --- | --- | --- | --- |
| 931969 / 2 | `57170064` | CJ PLACA 4X2 + 1 INTER.SIMPLES + 1 TOMADA 2P+T, LINHA LIZ | `PAL-MAT-FCCBEF710B0F` — Interruptor com 01 tecla simples 10A/250V + tomada 2P+T em placa 4″ x 2″ c/suporte | 5 UN |
| 238817 / 7 | `28525` | TUBO TIGRE PVC SOLDAVEL 25MM 6M | `PAL-MAT-758F880405F0` — Tubo PVC soldável, linha predial, NBR-5648, Ø 25 mm x 6 m | 152 VR |
| 238817 / 8 | `28526` | TUBO TIGRE PVC SOLDAVEL 32MM 6M | `PAL-MAT-B89B40A51A87` — Tubo PVC soldável, linha predial, NBR-5648, Ø 32 mm x 6 m | 15 VR |
| 238817 / 22 | `29050` | TUBO AQUATHERM 22MM TIGRE | `PAL-MAT-87540A996E45` — Tubo CPVC soldável PN 20, linha predial, NBR-15884-2, Ø 22 mm x 3 m | 40 VR |
| 238817 / 52 | `28705` | TUBO TIGRE PVC ESGOTO 75 MM 6 M | `PAL-MAT-86A74915D2B6` — Tubo PVC esgoto ponta-bolsa e virola, série N, Ø 75 mm x 6 m | 35 VR |
| 238817 / 76 | `28920` | TUBO PVC RIG SR 75 x 6 M TIGRE | `PAL-MAT-6D928A9BF23A` — Tubo PVC esgoto ponta-bolsa e virola, série R, Ø 75 mm x 6 m | 10 VR |
| 378140 / 1 | `001160` | ELETR.PRE.ZINC.LEVE 3/4'C/RL-TP | `PAL-MAT-86B9D351FD48` — Eletroduto em aço-carbono pré-zincado, classe leve, com luva, Ø 3/4″ x 3 m | 165 BRS → 165 VR |
| 79495 / 1 | `CG101.1` | TUBO GALV ACAB 5580M 26,9X2,65X6,0 BSP HDG | `PAL-MAT-AE3698E9FABA` — Tubo de aço carbono galvanizado, rosca BSP, Ø 3/4″ x 2,65 mm x 6 m | 40 KG → 4 VR |

## Conversões já utilizadas

Das 177 linhas, **155** conservaram a unidade e a quantidade, **16** mudaram só a unidade e **6** mudaram também a quantidade.

| Regra encontrada | Ocorrências fiscais | Tratamento no Obrasys |
| --- | ---: | --- |
| `UN → UN`, `VR → VR`, `M → M` | 138, 15 e 2 | Aplicar fator 1. Um tubo de 6 m mantido em varas entra como 1 VR por vara recebida. |
| `PEÇ/PÇ/PC/UND → UN` | 9 | Aplicar fator 1 aos casos validados. Preservar a unidade original. |
| `MT → M` | 5 | Aplicar fator 1. |
| `BRS → VR` | 2 | Aplicar fator 1 aos dois eletrodutos identificados. Vincular aos materiais de 3 m e exigir conferência se a descrição ou a embalagem indicar outro comprimento. |
| `KG → VR` | 6 | Usar a contagem conferida do lote. Guardar quilogramas fiscais, varas recebidas e eventual comprimento calculado. O quociente barras/peso fica como evidência da entrega. |

A aba `CONVERSOES` tem 24 referências. São 11 materiais em varas de 6 m, quatro em varas de 3 m, dois eletrodutos em barras de 3 m, uma peça de alumínio de 6 m e seis tubos galvanizados faturados por peso. Comprimento é atributo técnico do material. Um fator de **VR para M** só entra no movimento quando o material é controlado em metros e a origem está em varas. Quando a saída for anotada em metros e o estoque estiver em varas, dividir pelo comprimento cadastrado da vara. Exemplo da aba de saídas: **7,18 m ÷ 6 m = 1,196666… VR**, com lançamento de **1,197 VR** na precisão atual. Guardar os metros originais e o resultado de estoque para conciliação.

| NF-e / item | Medida do tubo na nota | Peso da nota | Contagem registrada | Equivalente de comprimento |
| --- | --- | ---: | ---: | ---: |
| 79495 / 1 | 26,9 × 2,65 mm | 40 kg | 4 VR | 24 m |
| 79495 / 2 | 42,4 × 3,35 mm | 451 kg | 23 VR | 138 m |
| 79774 / 1 | 60,3 × 3,75 mm | 157 kg | 5 VR | 30 m |
| 79495 / 3 | 76,1 × 3,75 mm | 797 kg | 20 VR | 120 m |
| 79496 / 1 | 88,9 × 4,00 mm | 147 kg | 3 VR | 18 m |
| 79496 / 2 | 114,3 × 4,50 mm | 1.577 kg | 22 VR | 132 m |
| **Total histórico** | | **3.169 kg** | **77 VR** | **462 m** |

A fórmula legada usa a contagem pelo nome e rateia as barras entre linhas de entrada com a mesma descrição na proporção do peso. As seis ocorrências conferidas têm a contagem correspondente no histórico. Na implementação, a quantidade física pertence ao item da entrega. Se o material tem unidade comercial em quilos e unidade de estoque em varas, a confirmação exige contagem ou regra técnica aprovada para aquele material.

## Testes do piloto

- Reprocessar as 24 notas em modo de prévia e conferir 177 destinos, as 16 equivalências de unidade e as seis contagens de tubos. Reenviar uma chave fiscal existente e repetir a carga do de-para sem gerar movimentos.
- Importar dois diâmetros vizinhos e as séries N e R do mesmo diâmetro. Conferir que cada um aponta para o cadastro correto e que uma descrição ambígua volta para revisão.
- Confirmar uma saída pela medição, depois acessá-la pelo estoque. Repetir no sentido inverso e testar dois pedidos de confirmação concorrentes. Em cada caso, conferir um único débito por item.
- Testar saída parcial, saldo insuficiente, divisão entre históricos, devolução e reabertura da medição. Conferir separadamente um consumo legado com débito e estorno anteriores.
- Fechar uma sessão de inventário de teste com sobra, falta, contagem repetida e movimentação depois da data de corte. Conferir que só a diferença aprovada ajusta o saldo.
- Reproduzir uma média de apartamentos comparáveis e o caso de compra para seis apartamentos. Conferir os totais diretamente contra as saídas confirmadas e o saldo disponível.

## Fontes

- [Notas fiscais — aba Itens](https://docs.google.com/spreadsheets/d/1ZGL3Gl-A5F1pbaAjzfVYqgSVqWyTbhcS5maF1MyNhAo/edit#gid=1136566750) e [controle de estoque do Palatium](https://docs.google.com/spreadsheets/d/1_4UlFyW2Ih4YxAzfLj83sH4TUSSED33ZnV582_xvsto/edit). Os números da reconciliação vêm das cópias locais de 23/11/2026 e do registro local `.tmp/palatium_recebimentos_auditoria.json`.
- [Recebimento e sugestões](../app/stock/receiving.py), [movimentação de estoque](../app/stock/services.py) e [relatórios atuais](../app/stock/stock_reports.py).
- [Aplicação por ambiente](../app/billing/views.py), [histórico de itens da medição](../app/billing/models.py), [consumo legado](../app/stock/measurement_consumption.py), [transições da medição](../app/billing/services/workflow.py) e [gancho de exclusão](../app/stock/signals.py).
