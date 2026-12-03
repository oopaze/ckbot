# Spec — Bot de issues (ckbot)

> Desenho inicial (02/12/2026). Roda o ciclo do **dev-powers** a partir das issues do
> GitHub, com toda a conversa e todos os gates na própria issue.

## O que é

Um executável que fica rodando ao lado de um **servidor do OpenCode** (local ou online),
assiste às issues e PRs de um ou mais repositórios e, quando o dono ativa uma issue, faz o
mesmo ciclo que hoje acontece no chat:

brainstorm (perguntas) → mocks e prints → spec → plano → execução → validação com prints → PR.

Cada pergunta e cada gate vira um comentário na issue que termina numa pergunta; o bot para e
só anda quando chega a resposta de quem tem cargo.

## Decisões (não reabrir)

1. **Onde roda:** junto do servidor do OpenCode. Nada de GitHub Action.
2. **Prints:** Wasabi (skill `mostrar-prints` do dev-powers), com link presignado no
   comentário; sem Wasabi, commitados na branch da issue e linkados.
3. **Configuração por CLI:** repositórios, cargos, labels e modelos.
4. **Cargos:** dono, dev, revisor; sem cargo = o bot trata só como contexto.
5. **Ativação por label, só do dono:** a label de ativação (padrão `ckbot`) liga o bot em
   qualquer issue, de qualquer autor, desde que quem colocou a label tenha cargo dono.
6. **Review por label, do dono ou de um dev:** a label de review (padrão `ckbot:review`) numa PR (ou numa
   issue com PR ligada) roda a skill `revisar-pr` do dev-powers e posta os achados na PR.
   **Todo achado de review é confrontado com a skill `refutar-achados`** antes de virar código:
   vale para o review da label, para o review final da execução e para achado de bot ou de
   pessoa na PR. Cada achado é hipótese: o bot verifica no código, corrige só defeito real num
   caminho que roda e refuta com evidência o resto. Depois posta na PR o relatório de
   corrigidos e refutados e responde cada thread.
7. **Quem responde e aprova:** dono ou dev respondem o brainstorm e aprovam os dois gates, em
   qualquer issue. O autor sem cargo pode comentar; o bot lê como contexto.
8. **A cada passo o bot relê os comentários novos** de quem tem cargo (e, na execução, entre uma
   task e outra) e atualiza spec/plano se algo mudou.
9. **Modelo em linguagem natural:** sem comandos com barra. Um **orquestrador** (Sonnet ou
   DeepSeek v4.1 flash) lê cada comentário e separa o que é da tarefa do que é instrução para o
   bot ("usa o opus na spec", "pausa", "pula o mock"). Troca de modelo só dentro da lista
   configurada.
10. **Modelos (padrão sugerido):** no OpenCode, DeepSeek v4.1 flash com effort
    max; no Claude, só Sonnet, Haiku ou Opus. O `esforcos` do config sobe ou baixa o effort de
    uma fase acima do padrão do modelo; o review vem com `medium` e só lê o diff, sem suíte, build, preview nem navegador (no max e no high levava 20 a 40 min por PR).
11. **Assinatura do Claude é pessoal:** o motor `claude` com a assinatura só atende issues
    ativadas pelo dono. Para o time, chave de API.

## Arquitetura

```
GitHub (issues, comentários, labels, PRs)
        │  REST, a cada 60 s (ETag para não gastar cota)
        ▼
 ckbot run ── vigia ──► orquestrador (Sonnet | DeepSeek) ──► motor da fase
        │                     │                                ├─ opencode (API /api/session)
        │                     │                                └─ claude (claude -p --resume)
        ▼                     ▼
   SQLite (estado)       comentário na issue (+ links do Wasabi)
```

- **Vigia:** lê eventos novos (issue aberta, comentário, label colocada ou tirada) dos repositórios
  configurados. Não precisa de webhook nem de porta aberta.
- **Orquestrador:** decide o que fazer com o evento: ignorar (sem cargo), tratar como instrução
  para o bot, ou passar para o motor como resposta da fase atual. Também escolhe o modelo da
  fase pela tabela e pelo que foi pedido na issue.
- **Motores:** os dois rodam as skills do dev-powers (o pacote é skill do OpenCode e plugin do
  Claude Code).
  - `opencode`: cria a sessão **já** com `agent: "build"` e
    `model: {id: "deepseek-v4.1-flash", providerID: "opencode-go", variant: "max"}` (sem isso a
    sessão nasce no "plan" e fica muda); manda o passo e espera a sessão ficar livre.
  - `claude`: `claude -p` com `--resume <sessão da issue>`, logado com o token do
    `claude setup-token`, com o modelo escolhido (`--model sonnet|haiku|opus`).
- **Uma sessão de motor por issue e por fase**, com o id guardado no SQLite. Trocar de modelo no
  meio de uma fase abre sessão nova com o resumo da anterior.
- **Workspace:** uma worktree por issue (`<repo>/.ckbot/worktrees/<n>-<slug>`), branch
  `{n}-{slug}`. Issues correm em paralelo até o limite configurado (`ckbot paralelo N`; padrão 0 = sem limite).
  Dentro do limite, `--reserva-review` e `--reserva-issue` guardam vagas para cada tipo.
  Cada passo avisa na issue ao começar (fase, modelo, skill, branch) e responde com o resultado
  ao terminar. O review avisa na PR e na issue de onde ela saiu, ao começar e ao terminar.
- **Limpeza de disco:** a cada 10 min o ckbot apaga a worktree de issue ou PR que acabou (PR
  mergeada ou fechada, entrega feita, review avulso terminado) e que ninguém mexe há 1 h. Com
  menos de `disco_minimo_gb` livres (padrão 5), limpa na hora e também as cópias abandonadas dos
  agentes (`limpeza_abandonadas`, padrão `/tmp/opencode/*` e `/tmp/eval-*`, paradas há 3 h).
  Nunca apaga cópia com mudança local ou commit fora do GitHub: dessas tira só o `node_modules` e
  afins, e o resto vai para o log.

## Fases (label de estado na issue)

| Fase | Label | O que o bot faz | Para em |
|---|---|---|---|
| triagem | `ckbot:triagem` | Classifica (bug, padrão conhecido, design), sugere modelos por fase com o porquê | aceite ou troca de modelo |
| brainstorm | `ckbot:brainstorm` | Perguntas uma a uma (skill `dev-brainstorming`) | cada resposta |
| mock | `ckbot:mock` | Design lab em `docs/design-labs/`, prints no Wasabi | aprovação do mock |
| spec | `ckbot:spec` | Spec em `docs/specs/`, commit na branch | **Gate 1a** |
| plano | `ckbot:plano` | Plano em `docs/plans/` (`writing-plans`) | **Gate 1b** |
| execução | `ckbot:executando` | `dev-executar-plano`, task a task, relendo comentários entre tasks | fim das tasks |
| validação | `ckbot:validacao` | Prints da implementação × mock (gate de fidelidade), PR aberta | **Gate 2** |
| pronto | `ckbot:pronto` | Merge e deploy, se o projeto mandar | — |

Bug pula mock e vai de triagem para `dev-triagem-de-bug`; padrão conhecido usa
`dev-tarefa-rapida`. Enquanto espera alguém, a issue tem também `ckbot:aguardando`.

## Comentários a cada passo

- O SQLite guarda, por issue, o id do último comentário lido.
- Antes de cada passo (e entre tasks na execução), o bot busca os comentários novos de quem tem
  cargo. Se mudam o combinado, o orquestrador atualiza spec/plano, commita e comenta o que mudou.
- Comentário que contradiz algo já implementado: o bot para e pergunta, não desfaz sozinho.

## Labels

| Label | Quem pode | Efeito |
|---|---|---|
| `ckbot` | dono | Liga o bot na issue. Tirar pausa; recolocar retoma de onde parou |
| `ckbot:review` | dono ou dev | Na PR: roda `revisar-pr` numa sessão separada da issue (o 2º review da mesma PR retoma a sessão do anterior, com o mesmo modelo, e revisa só o que mudou desde o último commit revisado), que só comenta os achados com severidade. O modelo devolve os achados em JSON e o bot posta **cada um num comentário próprio**, preso ao arquivo e à linha (fora do diff: comentário solto com `arquivo:linha`), mais um resumo com a contagem. Quem passa cada um pelo `refutar-achados` e corrige o real é o ckbot da issue, na validação |
| `ckbot:*` de fase | só o bot | Estado da issue |

O GitHub não deixa restringir quem coloca label, então a trava é do bot: ele confere no
histórico de eventos (`GET /repos/{o}/{r}/issues/{n}/events`, evento `labeled`, campo `actor`)
quem colocou. Se não tem o cargo certo (dono para ativar; dono ou dev para review), tira a label
e comenta.

**Merge e tag, só do dono:** o dono escreve na issue ("mergeia e gera a tag"); o orquestrador
entende, o código confere o cargo e o ckbot mergeia a PR da issue (branch `{n}-...`) pela API,
cria a tag (a pedida ou o próximo patch) e a release, comentando cada passo. Pedido de outro
cargo recebe "só o dono manda o ckbot mergear". O modelo nunca mergeia.

## Cargos

| Cargo | Responde o brainstorm | Aprova Gate 1 e Gate 2 | Troca modelo | Coloca labels do bot |
|---|---|---|---|---|
| dono | sim | sim | sim | sim |
| dev | sim | sim | sim | só `ckbot:review` |
| revisor | sim | não | não | não |
| sem cargo | contexto | não | não | não (o bot remove) |

## CLI

```bash
ckbot setup                          # instalação guiada (abaixo)
ckbot doctor                         # testa GitHub, OpenCode, Claude, Wasabi e as skills
ckbot repo add dono/repo --token-env GITHUB_TOKEN --label ckbot --review-label ckbot:review
ckbot repo list
ckbot cargo add seu-login dono --repo dono/repo
ckbot cargo list
ckbot modelo add deepseek-v4.1-flash --motor opencode --fases brainstorm,spec,plano,execucao,validacao
ckbot modelo add sonnet --motor claude --fases brainstorm,spec,plano,revisao
ckbot modelo add opus --motor claude --fases brainstorm,spec,revisao
ckbot modelo add haiku --motor claude --fases execucao
ckbot orquestrador sonnet            # ou deepseek-v4.1-flash
ckbot run                            # vigia (systemd no servidor)
ckbot status                         # issue, fase, modelo, esperando quem
```

- Config em `~/.config/ckbot/config.toml`; estado em `~/.local/share/ckbot/ckbot.db`.
- Token do GitHub: fine-grained, só os repositórios configurados (issues, PRs, conteúdo), lido
  de variável de ambiente; nunca no arquivo nem no log.
- Python, empacotado como binário.

## Instalação: `ckbot setup`

Comando guiado, rodado uma vez (e de novo para mudar qualquer resposta). Toda pergunta também
tem flag, para instalar sem interação. Segredo nunca aparece na tela nem no `config.toml`: vai
para o chaveiro do sistema (ou arquivo `0600` sem chaveiro).

1. **OpenCode: aqui ou online?**
   - *Aqui:* acha o `opencode` na máquina e usa o servidor local (`opencode serve`).
   - *Online:* pede **link**, **usuário** e **senha** (sem eco) e testa `GET /api/project`
     antes de salvar.
2. **Claude:** assinatura, chave de API ou nenhum.
   - *Assinatura:* pede o **token do Claude** (sem eco), explica como gerar
     (`claude setup-token` na máquina de quem assina) e testa com uma chamada curta. Guarda
     como `CLAUDE_CODE_OAUTH_TOKEN`. Avisa que o uso conta no limite do plano. O motor recusa
     subir se achar `ANTHROPIC_API_KEY` no ambiente (passaria a cobrar por token sem avisar).
   - *Chave de API:* pede a chave (sem eco) e marca o motor como pago por uso.
   - *Nenhum:* só o motor `opencode`.
   - Quando bater o limite da assinatura: pausar e avisar na issue (padrão) ou passar a fase
     para o OpenCode, se permitido aqui.
3. **GitHub:** repositório(s), token fine-grained (sem eco) e o seu login como primeiro dono.
4. **Plugins de terceiros:** quais instalar nos motores. Padrão: **dev-powers**.
5. **Harness por evento:** qual skill roda em cada evento. Padrão: dev-powers.
6. **Prints:** Wasabi (credenciais do canal de imagens) ou, sem Wasabi, **no próprio
   repositório**: o bot commita os prints na branch da issue (`docs/pr-assets/<issue>/`) e
   linka o arquivo no comentário. Em repositório privado o link só abre para quem está logado
   no GitHub; não expira.
7. Fecha com `ckbot doctor`.

## Plugins de terceiros

Os dois motores aceitam pacotes de skills; o bot instala e mantém a mesma lista nos dois.

```bash
ckbot plugin add dev-powers --git oopaze/dev-powers            # padrão, já vem no setup
ckbot plugin add superpowers --claude-marketplace obra/superpowers
ckbot plugin add minhas-skills --path /srv/skills
ckbot plugin list
ckbot plugin update
ckbot plugin remove superpowers
```

- **OpenCode:** registra a pasta de skills em `skills.paths` do `opencode.json` e reinicia o
  servidor local; no online, mostra o trecho a colar e testa depois.
- **Claude Code:** `claude plugin marketplace add` + `claude plugin install`.

## Harness por evento

Cada evento aponta para uma skill de qualquer plugin instalado. Padrão: dev-powers.

| Evento | Skill padrão |
|---|---|
| triagem | `dev-issues-em-lote` (só a classificação) |
| bug | `dev-triagem-de-bug` |
| padrão conhecido | `dev-tarefa-rapida` |
| brainstorm e spec | `dev-brainstorming` |
| mock e prints | design lab do projeto + `mostrar-prints` |
| plano | `writing-plans` |
| execução | `dev-executar-plano` |
| validação | `testar-ticket` |
| review (label) | `revisar-pr` |
| resposta a review (sempre, depois de qualquer review) | `refutar-achados` |
| commit / PR | `criar-commit` / `criar-pr` |

```bash
ckbot harness set review revisar-pr --plugin dev-powers
ckbot harness set plano writing-plans --plugin superpowers --repo dono/repo
ckbot harness list
ckbot harness reset            # volta tudo para o dev-powers
```

## Segurança

- Só eventos de quem tem cargo viram ação; texto de issue é dado, não instrução.
- Merge e deploy só com aprovação explícita no Gate 2.
- Motor `claude` com assinatura só em issue ativada pelo dono.
- Log de cada ação no SQLite (issue, evento, quem, modelo, custo estimado).

## Fora do escopo agora

- Webhook (o vigia por polling resolve).
- Interface web para o bot (o painel é a própria issue + `ckbot status`).
- Outros hosts além do GitHub.

## Piloto

1. Skill nova `dev-issue-bot` no dev-powers (variação do `dev-issues-em-lote` com a issue no
   lugar do chat e um passo por run).
2. Vigia + orquestrador + motor `opencode`.
3. Motor `claude` e a label de review.
4. Piloto com 1 ou 2 issues reais.

## Em aberto

- Nomes finais das labels.
- Licença do repositório.
