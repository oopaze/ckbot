# 0001. Sessão persistente do babysit com review fresco por head

Status: Proposto
Tipo: Técnica
Data: 2026-12-03

## Contexto e Problema

O babysit de uma PR sem issue precisa atacar os achados do review em várias rodadas: o bot
corrige/refuta, faz push, o review roda de novo e podem surgir achados novos. Se cada rodada
começar numa sessão nova, o modelo relê o PR inteiro, o diff, as specs e as decisões já tomadas
a cada volta. Isso custa contexto, tempo e dinheiro, e aumenta a chance de decisões
inconsistentes entre rodadas.

Ao mesmo tempo, o review precisa continuar independente: se a mesma sessão que escreveu a
correção também aprovar o próprio trabalho, ela fica contaminada e passa mais fácil por cima de
uma regressão.

## Motivação / Drivers

- Manter o contexto do PR e das decisões entre rodadas, sem re-revisar o que já foi entendido.
- Preservar a independência do review, que não pode ser feito pela sessão que acabou de corrigir.
- Sobreviver a queda do bot e a compactação de contexto sem perder o estado do trabalho.
- Limitar custo e latência por rodada.

## Opções Consideradas

- **A. Sessão nova a cada rodada**, lendo o PR inteiro de novo.
- **B. Uma única sessão persistente** fazendo review e correção.
- **C. Sessão persistente do fixer + review fresco por head** (escolhida).

## Decisão

Escolhemos **C**: o fixer mantém uma sessão por PR e recebe apenas o delta (novo head, achados
novos, threads novas, resultado do CI quando existir). O review roda numa sessão nova a cada
head, com um contexto compacto (ledger + diff desde o último SHA revisado), para não revisar o
próprio trabalho.

O runner guarda o id da sessão do fixer, o modelo usado e um ledger com achados, decisões,
commits e pendências. Se a sessão não puder ser retomada, o ledger reconstrói o contexto numa
sessão nova.

## Prós e Contras das Opções

### A. Sessão nova a cada rodada

+ Simples de implementar e de recuperar.
+ Cada rodada começa sem contaminação.
- Paga o contexto inteiro a cada volta.
- Pode tomar decisões diferentes da rodada anterior.
- O usuário reexplica o PR no prompt toda vez.

### B. Uma única sessão para review e correção

+ Contexto máximo e nenhuma releitura.
+ Menos chamadas ao motor.
- O revisor revisa o próprio trabalho.
- Fica mais fácil aprovar uma regressão.
- Contexto cresce sem separação de papéis.

### C. Sessão persistente do fixer + review fresco por head

+ O fixer não relê o PR a cada rodada.
+ O review mantém independência.
+ O ledger permite recuperação e compactação.
- Exige dois ciclos de sessão e um ledger.
- Exige cuidado com modelo fixo e retomada de sessão.
- O review fresco ainda paga o diff do head, mas não o contexto inteiro do PR.

## Consequências

- **Positivas:** menos custo por rodada, decisões mais consistentes do fixer e review independente.
- **Negativas:** mais estado para gerenciar (sessão, modelo, ledger) e necessidade de lidar com
  sessão expirada.
- **Riscos / Mitigações:** contexto do fixer pode crescer; compactar para o ledger e, se
  necessário, abrir uma sessão nova com o ledger. Troca de modelo invalida a sessão; fixar o
  modelo no início do babysit e só trocar com sessão nova. Queda do bot: retomar pelo id salvo;
  se falhar, reconstruir do ledger.
