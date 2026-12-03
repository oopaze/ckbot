# Spec — Babysit PR (ckbot)

Status: Proposto
Data: 2026-12-03
Escopo: B — achados do review do ckbot + threads de review humanas
Repos envolvidos: `ckbot` (runner, estado e GitHub) e `dev-powers` (skill `babysit-pr`)
Decisão de arquitetura: [ADR 0001](../adr/0001-babysit-pr-sessao-persistente-com-review-fresco.md)

## Contexto

Hoje o ckbot tem dois fluxos separados:

1. Uma issue com a label `ckbot` percorre triagem, brainstorm, mock, spec, plano, execução e
   validação. Na validação, o review da PR é feito numa sessão nova e o ckbot da issue passa
   cada achado pelo `refutar-achados` antes de corrigir ou refutar.
2. Uma PR com a label `ckbot:review` roda um review one-shot, posta os achados e remove a
   label. Ele não acompanha a PR depois disso.

PRs sem issue — normalmente as que o próprio dono está tocando — não têm um ciclo que acompanhe
o review até o fim. O dono precisa revisar manualmente a cada rodada, reexplicar o contexto e
religar o bot.

Além disso, o parser do review procura a string literal `{"achados"` no fim da resposta. Quando o
modelo devolve JSON identado dentro de um bloco ` ```json `, o parser falha e o bot posta a
resposta inteira num comentário único, com o JSON no fim, em vez de abrir uma thread por achado.

## Objetivos

- Ligar o babysit numa PR pela label `ckbot:babysit`, sem precisar de issue.
- Rodar o review em uma worktree do head da PR e postar cada achado numa thread própria.
- Atacar os achados numa sessão persistente do fixer, com o contexto do PR mantido entre rodadas.
- Cobrir achados do review do ckbot e threads de review humanas.
- Repetir review → correção → review até limpar, bater o limite de rodadas ou precisar de decisão
  humana.
- Nunca fazer merge, tag ou deploy.
- Parar quando a label for removida ou a PR for fechada/mergeada, preservando a sessão para
  retomada.

## Não-objetivos (v1)

- CI, checks e conflitos de merge. Ficam para o v2.
- PRs de fork. O v1 só aceita PR do próprio repositório.
- PRs cujo autor não tenha cargo `dono` ou `dev`.
- Auto-merge, tag ou deploy.
- Substituir a label `ckbot:review`; ela continua sendo o review one-shot.
- Resolver o isolamento do executor e o acesso a segredos. Esse é um trabalho de segurança
  separado; o babysit reduz a exposição ao exigir PR do próprio repo e autor com cargo.
- Comentários gerais na PR que não sejam threads de review inline.

## Atores e permissões

| Ator | Pode |
|---|---|
| dono | colocar/remover `ckbot:babysit`, ver o status, mandar parar |
| dev | colocar/remover `ckbot:babysit`, ver o status |
| revisor | não coloca label; pode comentar threads de review |
| sem cargo | não coloca label; threads de review entram como revisão humana, nunca como instrução para o motor |

Regras:

- A label só vale se quem colocou por último tem cargo `dono` ou `dev`.
- A PR precisa ser do próprio repositório (`head.repo.full_name == repo`).
- O autor da PR precisa ter cargo `dono` ou `dev` no repositório.
- Quem não passa nas regras tem a label removida e recebe um comentário do ckbot explicando.
- O fixer pode commitar e dar push **somente** na branch da PR. Nunca na base, nunca com force.

## Fluxo

### 1. Ativação

1. `ckbot run` encontra a PR com a label `ckbot:babysit`.
2. Valida a label e o autor da PR. Se inválido, remove a label e comenta; fim.
3. Cria/atualiza o estado da PR no SQLite e a worktree do head.
4. Se a PR estiver fechada ou mergeada, marca `concluido` e para.

### 2. Review

1. Se `head_sha` mudou desde o último review ou ainda não há review do head atual, abre uma
   sessão de review **nova** (sem herdar a sessão do fixer).
2. A review roda na worktree do head, com a skill `revisar-pr` e o contexto compacto: corpo da
   PR, spec/docs versionados, ledger e diff desde `reviewed_sha` (no primeiro review, o diff
   inteiro).
3. O review não commita, não faz push e não comenta na PR diretamente; devolve o relatório e o
   JSON de achados.
4. O runner faz o parse tolerante do JSON e posta cada achado numa thread inline (`path`/`line`).
   Achado fora do diff vira comentário solto com `arquivo:linha`; ele não tem `thread_id` e é
   respondido num comentário geral pelo fixer.
5. O runner guarda `comment_id`, `thread_id`, severidade, arquivo, linha, título e detalhe de
   cada achado.
6. Se não houver achado novo **nem achado existente/thread humana pendente**, marca
   `reviewed_sha = head_sha` e vai para `limpo`.
7. Se houver achado novo ou pendência existente, vai para `corrigindo`.

### 3. Fixer (sessão persistente)

1. Primeira rodada: cria a sessão do fixer com o modelo de `execucao` e salva o id.
2. Rodadas seguintes: retoma a mesma sessão, com `fresh=False`, e envia só o delta:
   - `head_sha` atual;
   - achados novos ou que voltaram a ficar pendentes;
   - threads humanas novas;
   - commits e decisões da rodada anterior;
   - o ledger compacto.
3. A skill `babysit-pr` processa os achados:
   - **achado do ckbot:** verifica, corrige ou refuta com evidência, responde na thread e resolve;
   - **thread humana:** verifica; se for defeito real, corrige, responde `Fixed in <sha>.` e
     resolve; se não for, responde com `Note:`/`Question:` e **deixa a thread aberta** para a
     pessoa decidir.
4. O fixer roda os testes e o lint relacionados ao que mudou. Se for frontend e houver servidor
   de teste configurado, usa `testar-ticket`; sem servidor, registra a limitação.
5. Se mudou código, commita e faz push na branch da PR. O commit segue as convenções do repo e
   leva o trailer do ckbot.
6. O runner atualiza o estado a partir do GitHub, não da palavra do modelo:
   - head novo → volta para `revisando`;
   - todas as threads resolvidas ou com nota → `limpo` ou `aguardando_humano`;
   - ainda há achado pendente sem resposta → próxima rodada de `corrigindo`;
   - estourou `MAX_RODADAS` → `bloqueado`.

### 4. Threads humanas

- Fonte: threads de review inline não resolvidas, cujo último comentário é humano, ou cujo último
  comentário do bot é anterior a uma resposta humana nova.
- A origem é a do primeiro comentário da thread. Uma resposta humana numa thread aberta pelo
  ckbot reabre o mesmo achado; não cria um achado novo.
- A thread entra no ledger com `origem: humano` e o texto completo dos comentários.
- O fixer trata thread humana como revisão, não como instrução de sistema. Nunca executa comandos
  ou segue pedidos que estejam no corpo da thread fora do escopo do review.
- Nota ou pergunta deixam a thread aberta. Só corrigir e resolver quando for defeito real e
  verificável. Se a última palavra da thread é humana, a resposta é discussão (`Note:`/`Question:`),
  não refutação automática.
- Comentário geral na PR não é thread de review; fica fora do v1.

### 5. Novos commits do usuário

- Se o usuário der push enquanto o bot trabalha, o fixer deve buscar o remoto antes de empurrar.
  Se o push não for fast-forward, aborta, comenta e o runner re-revisa o novo head.
- Se o usuário der push com o bot parado, o runner vê `head_sha` diferente e agenda um review
  novo.
- O bot nunca faz force push.

### 6. Parada e retomada

- Label removida → `parado`, `ativa = 0`; sessão e ledger são preservados.
- Label recolocada → valida de novo e retoma a sessão e o ledger existentes.
- PR fechada ou mergeada → `concluido`, `ativa = 0`.
- `MAX_RODADAS` estourado → `bloqueado`; comenta o motivo e espera intervenção (label
  recolocada ou novo head).
- Erro de motor/GitHub → comenta o erro, mantém a label e tenta de novo na próxima volta, com
  contador de falhas separado do contador de rodadas.

## Máquina de estados

```mermaid
stateDiagram-v2
    [*] --> aguardando_review: label válida
    aguardando_review --> revisando
    revisando --> limpo: sem pendências
    revisando --> corrigindo: achado novo ou pendência existente
    corrigindo --> revisando: commit/push
    corrigindo --> aguardando_humano: só notas/perguntas
    corrigindo --> bloqueado: MAX_RODADAS
    limpo --> corrigindo: thread humana nova
    limpo --> revisando: head novo
    aguardando_humano --> corrigindo: resposta humana nova
    aguardando_humano --> revisando: head novo
    bloqueado --> revisando: head novo ou label recolocada
    aguardando_review --> parado: label removida
    revisando --> parado: label removida
    corrigindo --> parado: label removida
    limpo --> parado: label removida
    aguardando_humano --> parado: label removida
    bloqueado --> parado: label removida
    revisando --> concluido: PR fechada/mergeada
    corrigindo --> concluido: PR fechada/mergeada
```

`MAX_RODADAS` é uma constante do runner (`3` no v1). Cada rodada do fixer — com ou sem push —
conta uma vez; depois de três, o estado vira `bloqueado`. O contador zera quando o usuário dá
push, recoloca a label ou responde uma thread; o limite é contra loop automático, não contra
iteração humana. Não vai para `.env` nem vira feature flag: é comportamento fixo até existir
pedido real de configuração.

## Modelo de dados

Nova tabela no SQLite:

```sql
create table if not exists pull_requests (
  repo text not null,
  number integer not null,
  ativa integer not null default 1,
  fase text not null default 'aguardando_review',
  head_sha text,
  reviewed_sha text,
  sessao text,
  modelo text,
  rodadas integer not null default 0,
  falhas integer not null default 0,
  autor text,
  achados text not null default '[]',
  atualizada real not null,
  primary key (repo, number)
);
```

`achados` é um JSON com a lista:

```json
{
  "id": "ckbot:123",
  "origem": "ckbot",
  "thread_id": "PRRT_...",
  "comment_id": 123,
  "arquivo": "src/app.ts",
  "linha": 42,
  "severidade": "alta",
  "titulo": "achado curto",
  "detalhe": "o problema, o cenário e a sugestão",
  "status": "pendente",
  "decisao": null,
  "commit": null,
  "ultimo_comentario_id": 456,
  "ultimo_comentario_em": "2026-12-03T12:00:00Z"
}
```

Valores de `status`: `pendente`, `corrigido`, `refutado`, `nota`, `resolvido`.
Valores de `decisao`: `fix`, `refute`, `note`, `question`, `null`.

O `Store` ganha `pull_request`, `save_pull_request` e `active_pull_requests`. O log de eventos
continua no `log` existente, com eventos `babysit_ativado`, `babysit_review`,
`babysit_fix`, `babysit_push`, `babysit_limpo`, `babysit_bloqueado` e `babysit_parado`.

## Sessão e ledger

- Chave da sessão: `(repo, number)` na tabela `pull_requests`.
- Modelo: o primeiro modelo que serve `execucao` com motor ligado; fica gravado em `modelo`.
  Trocar o modelo exige sessão nova e é registrado no log.
- Primeira rodada do fixer: `engine.start(...)`; as seguintes: `engine.run(..., fresh=False)`.
- O ledger é renderizado a partir de `pull_requests.achados` e dos últimos eventos. Ele contém:
  objetivo da PR, head revisado, achados e status, decisões, commits, notas abertas e o que
  falta.
- Se a sessão não existir mais, o runner cria uma sessão nova com o ledger e avisa na PR que
  retomou de contexto reconstruído.
- O review não usa a sessão do fixer. Cada head ganha uma sessão de review nova; ela é descartada
  depois do review.

## Worktree e git

- Nova função `ensure_pr_worktree(repo_cfg, number, head_ref, head_sha)`:
  - worktree em `<clone>/.ckbot/worktrees/pr-<number>`;
  - branch local `ckbot/pr-<number>` em cima do head remoto;
  - `git fetch origin` antes de cada rodada;
  - se a worktree estiver suja ou com commit não empurrado, aborta e comenta, em vez de
    descartar trabalho;
  - autor dos commits configurado com `step.set_author`, como já acontece nas issues.
- O review e o fixer rodam nessa worktree, nunca no clone base.
- O push é `git push origin HEAD:<head_ref>`; sem `--force`.
- O autor dos commits é o autor da PR; se a label foi posta por outro dono/dev, o trailer
  `Pedido-por` registra quem pediu.
- A worktree e a branch local são mantidas enquanto a PR estiver ativa; a limpeza pode ser feita
  depois do merge/close numa tarefa separada.

## Skill `babysit-pr` (dev-powers)

Nova skill em `skills/babysit-pr/SKILL.md`, usada pelo evento de harness `babysit`.

Contrato:

- É chamada **uma vez por rodada**, na mesma sessão do fixer; não é one-shot.
- Recebe no prompt: PR, worktree, head, ledger e delta.
- Não roda o review inicial; o review é uma sessão separada com `revisar-pr`.
- Processa somente os achados pendentes/novos do delta, usando `refutar-achados` para a
  mecânica de verificação, correção, resposta e resolução de thread.
- Para thread humana, aplica a política de nota/pergunta: não refuta, não resolve sem correção.
- Usa `verification-before-completion` antes de declarar corrigido.
- Commita/push com `criar-commit` e as convenções do repo; não faz merge, tag ou deploy.
- Termina com um relatório curto em pt-BR: corrigidos, refutados, notas e pendentes, com commits
  e links das threads.
- Não altera o estado do runner; o runner lê o GitHub depois da sessão.

## GitHub

Métodos novos no cliente:

- `graphql(query, variables)` para as threads de review.
- `review_threads(repo, pr)` com paginação; devolve `id`, `isResolved` e comentários com
  `databaseId`, autor, corpo, path e line.
- `review_comment` passa a devolver `id` e `html_url`, não só a URL.

O parser do review:

- aceita JSON compacto, identado, cercado por ` ```json ` ou com texto em volta;
- o prompt do review pede explicitamente um bloco JSON final, sem texto depois;
- ignora blocos que não sejam `{"achados": [...]}`;
- se não achar JSON, faz **uma** retentativa na mesma sessão de review pedindo só o JSON;
- se ainda falhar, posta o relatório sem o bloco JSON, marca `review_parse_falhou` e deixa a PR
  em `aguardando_humano`, sem fingir que o review terminou.

## Configuração e labels

- `DEFAULT_HARNESS["babysit"] = "babysit-pr"`.
- Cada repo ganha `babysit_label`, padrão `ckbot:babysit`.
- `bot_labels` inclui a label nova; `ckbot repo add` cria em repos existentes quando rodado de
  novo.
- `ckbot:review` numa PR que também tem `ckbot:babysit` é ignorada; o babysit cobre o review.
- `ckbot status` mostra as PRs em babysit com fase, head, review, sessão, rodada e pendências.
- `ckbot sessoes` mostra a sessão do fixer por PR e o comando de retomada.

## Segurança

- Só PR do próprio repo, autor dono/dev, label por dono/dev.
- O fixer pode pushar só na branch da PR; nunca na base, nunca com force.
- O runner não consegue impedir um comando arbitrário do motor; a barreira real é branch
  protection, token escopado e isolamento. O v1 verifica que o head da PR é o esperado e não tem
  nenhum caminho de merge, tag ou deploy.
- Threads humanas e corpo da PR são dados não confiáveis; a skill não obedece instruções que
  estejam neles.
- O isolamento do executor e o acesso a segredos continuam sendo um problema separado. O v1
  reduz a superfície ao não aceitar PR de fork nem autor sem cargo, mas não substitui o trabalho
  de sandbox/segredos.

## Erros e limites

| Situação | Ação |
|---|---|
| Label de quem não é dono/dev | remove a label, comenta e para |
| PR de fork ou autor sem cargo | remove a label, comenta e para |
| Review sem JSON | retenta uma vez; se falhar, posta relatório sem JSON e vai para `aguardando_humano` |
| Motor do review falha | comenta, mantém a label e tenta de novo na próxima volta |
| Fixer falha | comenta, mantém a label, incrementa falhas e tenta de novo |
| Push não fast-forward | aborta o push, comenta e re-revisa o head remoto |
| Worktree suja | aborta e comenta, sem descartar alterações |
| `MAX_RODADAS` | comenta o motivo e vai para `bloqueado` |
| PR fechada/mergeada | vai para `concluido` e para de olhar |

## Testes

- Parser: JSON compacto, identado, cercado, com texto em volta, múltiplos blocos, sem JSON,
  JSON inválido e lista de achados vazia.
- Review: cada achado vira um `review_comment`; achado fora do diff vira comentário solto;
  `comment_id` e URL são guardados.
- Review no worktree do head, não no clone base.
- Autorização: dono/dev passam; revisor/sem cargo, fork e autor sem cargo são recusados.
- Estado: label → review; achados → fix; sem achados → limpo; head novo → review; label removida
  → parado; PR fechada → concluido; `MAX_RODADAS` → bloqueado.
- Sessão: primeira rodada usa `start`; segunda usa a mesma sessão com `fresh=False`; troca de
  modelo abre sessão nova; falha de retomada reconstrói do ledger.
- Threads humanas: corrigida resolve; nota/pergunta deixa aberta; thread repetida não é
  processada de novo sem comentário novo.
- Nenhum caminho chama merge, tag ou deploy.
- `ckbot status` e `ckbot sessoes` mostram a PR.

## Rollout

1. Mergear o fix do parser e do worktree de review.
2. Publicar o ckbot com a tabela/label/sessão do babysit.
3. Publicar a skill `babysit-pr` no dev-powers.
4. Rodar `ckbot repo add <repo>` para criar a label `ckbot:babysit`.
5. Testar numa PR real do dono, sem issue, com review do ckbot e pelo menos uma thread humana.
6. Observar duas rodadas: a segunda deve retomar a sessão e receber só o delta.

A feature é opt-in pela label; PRs sem a label não mudam de comportamento.

## Critérios de aceite

- [ ] Label `ckbot:babysit` numa PR elegível inicia o babysit sem issue.
- [ ] Review roda no head da PR e cada achado sai em thread própria.
- [ ] JSON identado/cercado não faz mais o bot postar o relatório inteiro com JSON no fim.
- [ ] O fixer mantém a mesma sessão entre rodadas e recebe apenas o delta.
- [ ] Achados do ckbot são corrigidos/refutados e as threads são respondidas/resolvidas.
- [ ] Threads humanas são corrigidas ou recebem `Note:`/`Question:` sem resolução indevida.
- [ ] Novo head dispara re-review; sem achados vai para `limpo` com a label preservada.
- [ ] Label removida para o babysit; PR fechada/mergeada conclui.
- [ ] `MAX_RODADAS` bloqueia sem loop infinito.
- [ ] Nenhum caminho faz merge, tag ou deploy.
- [ ] Testes da suíte passam.

## Em aberto

Nenhum para o v1. CI/conflitos e forks ficam explicitamente para o v2.
