# Plano — Piloto do ckbot

> Base: `docs/specs/2026-12-02-ckbot-design.md`. Python ≥ 3.11, **só stdlib** no núcleo.
> Testes com `unittest` (rodam também com `pytest`).

## Ajustes da spec para o piloto (decididos aqui)

- **Config em JSON** (`~/.config/ckbot/config.json`): o stdlib lê TOML mas não escreve.
- **Segredos em arquivo `0600`** (`~/.config/ckbot/secrets.json`); chaveiro do sistema fica
  para depois.
- **A skill do bot mora neste repositório** (`skills/ckbot-issue/`), não no dev-powers: é o
  protocolo de conversa na issue (um passo por vez, terminar numa pergunta, rodapé de estado).
  As fases continuam chamando as skills do dev-powers pela tabela de harness.
- **Merge e deploy ficam manuais no piloto:** aprovado o Gate 2, o bot avisa que a PR está
  pronta. O merge automático entra depois do piloto.
- **Entre tasks**, o motor chama `ckbot comentarios <repo> <issue>` para ler o que chegou; por
  isso o `ckbot` precisa estar instalado na mesma máquina do motor.

## Protocolo de estado

Toda resposta do motor termina com um comentário HTML invisível no GitHub:

```
<!-- ckbot: {"fase": "spec", "proxima": "plano", "aguardando": true} -->
```

O bot lê esse rodapé para trocar as labels de fase. Sem rodapé, a fase não muda e a issue fica
aguardando.

## Tasks

1. **Pacote e config** — `ckbot/config.py`: carregar/salvar JSON, repositórios, cargos, modelos,
   orquestrador, plugins, harness (padrão dev-powers). Segredos em `ckbot/secrets.py`.
2. **Estado** — `ckbot/store.py` (SQLite): issue (repo, número, ativa, fase, último comentário
   lido, sessões por fase, modelos escolhidos) e log de ações.
3. **GitHub** — `ckbot/github.py` (urllib): issues com label, comentários desde um id, eventos
   da issue (quem colocou a label), comentar, pôr/tirar label, PR ligada.
4. **Cargos e labels** — `ckbot/access.py`: cargo de um login; ativação só se o `labeled` veio
   de um dono; remover label de quem não é dono.
5. **Motores** — `ckbot/engines.py`: `OpenCode` (sessão com agent `build` + modelo na criação,
   prompt, espera, última resposta) e `Claude` (`claude -p --output-format json`, `--resume`,
   `--model`; recusa `ANTHROPIC_API_KEY` com assinatura).
6. **Orquestrador** — `ckbot/orchestrator.py`: lê comentários novos de quem tem cargo e devolve
   `{"instrucoes": [...], "para_o_motor": "..."}`; troca de modelo só dentro da lista.
7. **Passo** — `ckbot/step.py`: monta o prompt da fase (skill do harness + protocolo + issue +
   comentários + cargos), roda o motor, posta a resposta, aplica o rodapé (labels).
8. **Vigia** — `ckbot/runner.py`: a cada N s, por repositório: issues com a label de ativação
   (confere dono), PRs com a label de review (review + `refutar-achados`), comentários novos.
9. **Skill** — `skills/ckbot-issue/SKILL.md`: o protocolo.
10. **CLI** — `ckbot/cli.py`: `setup`, `doctor`, `repo`, `cargo`, `modelo`, `orquestrador`,
    `plugin`, `harness`, `run`, `status`, `comentarios`.
11. **Testes** — config, store, acesso por label, orquestrador (validação de modelo), rodapé de
    estado, passo com motor falso.

## Fora do piloto

Merge/deploy automáticos, chaveiro do sistema, webhook, binário empacotado.
