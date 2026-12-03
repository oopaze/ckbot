# ckbot

Bot que roda o ciclo de desenvolvimento a partir das **issues do GitHub**:

brainstorm (perguntas) → mocks e prints → spec → plano → execução → validação com prints → PR.

Toda a conversa e todos os gates ficam na própria issue. Cada pergunta vira um comentário; o bot
para e só anda quando chega a resposta de quem tem cargo no repositório.

> **Estado:** piloto (v0.1). Spec em
> [`docs/specs/2026-12-02-ckbot-design.md`](docs/specs/2026-12-02-ckbot-design.md) e plano em
> [`docs/plans/2026-12-02-ckbot-piloto-plano.md`](docs/plans/2026-12-02-ckbot-piloto-plano.md).
> Aprovado o Gate 2, o bot avisa que a PR está pronta. Só o **dono** manda mergear, escrevendo na
> issue ("mergeia e gera a tag"): o ckbot mergeia, cria a tag e a release e comenta cada passo.

## Como funciona

- **Vigia:** `ckbot run` consulta as issues e PRs dos repositórios configurados (sem webhook).
- **Ativação por label:** o dono coloca a label `ckbot` numa issue (de qualquer autor) e o bot
  começa pela triagem. Label colocada por quem não é dono é removida.
- **Review por label:** `ckbot:review` numa PR roda a skill de revisão e posta os achados.
- **Cargos:** dono, dev e revisor. Comentário de quem não tem cargo é só contexto.
- **Modelos:** você pede em linguagem natural na issue ("usa o opus na spec"); um modelo
  orquestrador entende e troca, sempre dentro da lista configurada.
- **Dois motores:** [OpenCode](https://opencode.ai) (servidor local ou online) e
  [Claude Code](https://claude.com/claude-code) em modo headless (com assinatura ou chave de API).
- **Skills:** por padrão o fluxo do [dev-powers](https://github.com/oopaze/dev-powers); cada
  evento pode apontar para uma skill de outro plugin.
- **Prints:** Wasabi, ou commitados na própria branch da issue.

## Instalação

Python 3.11+, sem dependências. Instale na mesma máquina do motor (o motor chama
`ckbot comentarios` entre as tasks):

```bash
git clone https://github.com/oopaze/ckbot.git && cd ckbot
pip install -e .
ckbot setup     # OpenCode (aqui ou online), Claude (assinatura, API ou nenhum), GitHub, plugins, prints
ckbot doctor    # testa tudo
ckbot servico instalar --depois-de opencode-v2.service   # sobe com o servidor e volta se cair
```

Configuração em `~/.config/ckbot/config.json`; segredos (senha do OpenCode, token do Claude,
token do GitHub) em `~/.config/ckbot/secrets.json` com permissão `0600`, nunca no config.

Para testar sem serviço: `ckbot run --uma-vez`. Logs do serviço: `journalctl -u ckbot -f`.

## Atualização automática (por versão)

Antes de **todo** comando, o ckbot confere a versão mais nova:

- do próprio ckbot e de cada plugin baixado por git (ex.: dev-powers);
- repositório com tags `vX.Y.Z` vai para a tag mais nova; sem tags, segue a branch padrão;
- se o ckbot mudou, o comando roda de novo já com o código novo;
- o `ckbot run` também confere a cada 10 min (`atualizar_a_cada_minutos`), sempre entre uma
  volta e outra, nunca no meio de um passo;
- avisa quando tem versão nova ("[ckbot] ckbot: versão nova v0.2.1 → v0.2.2. Atualizando…"), no terminal e no log do serviço;
- clone com alteração local não é tocado (só avisa que tem versão nova).
- o `ckbot run` reinicia na hora com a versão nova. Passo no OpenCode segue rodando no servidor
  dele e, na volta, o ckbot se reconecta à mesma sessão e espera, sem mandar o pedido de novo. Só
  passo no Claude (o `claude -p` morre junto) faz o ckbot esperar ele acabar antes de reiniciar.

`ckbot versao` mostra o que está instalado. Desligar: `CKBOT_NO_UPDATE=1` ou
`"auto_update": false` no config.

**Publicar uma versão:** subir `version` no `pyproject.toml` e em `ckbot/__init__.py`, commitar e
`git tag vX.Y.Z && git push origin vX.Y.Z`.

## Comandos

```bash
ckbot repo add dono/repo --caminho /srv/repo --base main --label ckbot --review-label ckbot:review   # cria as labels do ckbot no repo
ckbot repo remove dono/repo                           # tira da config e apaga as labels
ckbot cargo add seu-login dono --repo dono/repo      # dono | dev | revisor
ckbot modelo add opus --motor claude --esforco high --fases brainstorm,spec,review
ckbot orquestrador sonnet                             # quem entende os comentários
ckbot paralelo 3                                      # issues ao mesmo tempo (0 = sem limite, o padrão)
ckbot paralelo 5 --reserva-review 1 --reserva-issue 2 # vagas sempre guardadas para cada tipo
ckbot intervalo 30                                    # segundos entre uma olhada no GitHub e outra (padrão 60)
ckbot sessoes dono/repo#7                             # sessão de cada passo e o comando para retomar
ckbot plugin add superpowers --git obra/superpowers  # ou --path /pasta ou --marketplace
ckbot harness set plano writing-plans --repo dono/repo
ckbot status                                          # issues, fase, modelos, quem está aguardando
ckbot comentarios dono/repo 42                        # para o motor: comentários novos
```

## Na issue

1. O dono coloca a label `ckbot`. O bot comenta a triagem (tipo de trabalho e modelos sugeridos).
2. Cada resposta de dono ou dev leva o bot ao próximo passo: perguntas do brainstorm, mock com
   prints, spec, plano (Gate 1), execução, validação com prints (Gate 2).
3. Peça em português: "usa o opus na spec com effort max", "sobe o effort da execução", "pausa", "pula o mock". Modelo ou effort fora da lista é
   recusado com a lista dos que existem.
4. Tirar a label pausa; recolocar retoma.
Todo comentário do bot começa com quem fala: `🤖 ck-vigia` (labels, espera, pausa), `ck-triador`,
`ck-planner` (brainstorm, spec, plano), `ck-designer` (mock), `ck-executor`, `ck-validador`,
`ck-revisor` e `ck-release` (merge e tag). Com token pessoal, é assim que se separa do dono.
O cabeçalho é `etiqueta · sessão · modelo`, já no aviso de início. Se o bot cair no meio de um passo,
na volta ele avisa ("caí no meio da fase X") e retoma na mesma sessão. Os commits de cada passo saem
no nome de quem pediu (quem ativou a issue ou o último dono/dev que comentou), com as linhas
`Ckbot: <etiqueta> · sessão <id> · <modelo>` e `Pedido-por: @login` no fim da mensagem.

5. Em PR, a label `ckbot:review` roda o review numa sessão separada da issue, que só comenta os achados na PR. Recolocar a label retoma a sessão do review anterior da PR e revisa só o que mudou.
   Na validação, o ckbot da issue passa cada achado pelo `refutar-achados` e corrige o que não for refutável.

## Babysit de PR

PRs sem issue podem ser acompanhadas pela label `ckbot:babysit` (dono ou dev, PR do próprio repo).
Enquanto a label estiver lá:

- o review roda numa sessão nova a cada head, no worktree da PR, e cada achado vira uma thread;
- um fixer persistente recebe só o delta + ledger e, para cada achado do ckbot ou thread humana,
  corrige o que for defeito real e refuta o resto com evidência (skills `babysit` e `refutar` do
  harness do perfil: `babysit-pr` + `refutar-achados` no padrão, `nb-refute` no `autopilot`);
- thread humana só é resolvida quando há correção real; caso contrário fica `Note:`/`Question:`
  aberta para a pessoa decidir;
- o ciclo review → correção → review não tem limite de rodadas (`babysit_rodadas` no perfil põe um
  teto, se quiser); para quando uma rodada termina sem commit e com achado pendente (espera uma
  pessoa), quando a label é removida ou quando a PR fecha;
- quando a PR fica sem achado pendente nem pergunta aberta, ganha a label `ckbot:pronto`
  (`ready_label` na config do repo troca o nome); perde a label se um achado novo reabrir o ciclo;
- nunca faz merge, tag ou deploy.

As labels do ckbot são criadas sozinhas na primeira volta do `ckbot run` (e também por
`ckbot repo add <dono/repo>`). O status aparece em `ckbot status` e a sessão do fixer em
`ckbot sessoes <dono/repo#n>`.

## Perfis

Um ckbot só para usos diferentes: o que muda de uma instalação para outra é campo de perfil, nunca
uma cópia do código. Cada repositório escolhe o seu (`ckbot repo add dono/repo --perfil autopilot`);
sem escolha vale `dev-powers`, o comportamento de sempre. `perfis` no `config.json` ajusta campos.

| Campo | `dev-powers` (padrão) | `autopilot` |
|---|---|---|
| `idioma` | pt-BR | en (comentários do ckbot e instrução de idioma aos modelos) |
| `fluxo` | `fases`: triagem → … → pronto, com gates | `nb`: fila por impacto do plugin nb-powers, sem gates |
| `harness` | skills do dev-powers | `nb-triage`, `nb-sieve`, `nb-plan`, `nb-fix`, `nb-review`, `nb-refute` |
| `merge_por` | dono | dono e dev |
| `tag_no_merge` | sim | não (só merge; nunca tag, release ou deploy) |
| `plugin_fluxo` | — | `nb-powers` (traz o `scripts/nb.py`) |

### Fluxo `nb` (perfil `autopilot`)

- Label `nb: solve` numa issue (dono ou dev): prepara e resolve aquela issue.
- Label `nb: batch` numa issue cujo corpo traz `search: label:P0` (busca do GitHub) ou
  `numbers: 12, 13`; sem nada, todas as abertas. O ckbot posta a ordem por impacto e as propostas
  para fechar (não fecha nada sozinho).
- Preparo: `nb.py` (fetch, lotes, ingest, unidades) + uma sessão por lote com a skill e o
  modelo/effort que o `nb.py routes` manda.
- Cada unidade: `nb-plan` quando a rota pede, `nb-fix` numa worktree, e a PR ganha `ckbot:babysit`:
  o loop de review é o babysit. Limpo → `nb: reviewed`, comentário "Done… reply merge it" na issue.
- "merge it" de dono ou dev (na issue ou na PR) mergeia a PR da unidade; labels `status: …` das PRs
  são atualizadas a cada 10 voltas pelo `nb.py prs --apply`.

### Instalar com o perfil `autopilot` (ex.: só Claude, sem OpenCode)

```bash
gh auth login && gh auth setup-git          # o nb.py usa o gh; o git clona o plugin privado
pip install -e .                            # neste clone do ckbot
ckbot setup                                 # OpenCode: nenhum · Claude: assinatura
ckbot plugin remove dev-powers              # se a conta não acessa o dev-powers
ckbot plugin add nb-powers --git <dono>/nb-powers
ckbot repo add <dono>/<repo> --caminho /srv/<repo> --perfil autopilot
ckbot cargo add <login-do-dono> dono --repo <dono>/<repo>
ckbot modelo add sonnet --motor claude --esforco high --fases triagem,execucao,review
ckbot modelo add opus --motor claude --esforco medium --fases brainstorm,spec
ckbot orquestrador sonnet
ckbot paralelo 3 --reserva-review 1
ckbot servico
```

O babysit escolhe o fixer pelo modelo da fase `execucao` e o revisor pela fase `review`: deixe o
`sonnet` nessas fases no perfil `autopilot`.

## Testes

```bash
python3 -m unittest discover -s tests
```
