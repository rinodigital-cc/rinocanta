# Canal de atualização do RINO CANTA LAB

O vigia do LAB (no Mac) lê `manifest.json` a cada 15 minutos. Quando a versão é mais nova que a instalada,
baixa os arquivos listados, confere o sha256 de cada um, faz backup, instala, roda `testes_estavel.py`
e volta tudo sozinho se algum teste falhar. Só aceita nomes simples `.py/.js/.json/.txt`.

Nada aqui contém senhas, tokens ou dados do canal.
