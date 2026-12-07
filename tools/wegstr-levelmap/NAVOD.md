# Export mapy auto-levelu z Wegstr 3.2.0 – návod

## Obsah

| soubor | co to je |
| --- | --- |
| `wegstr-levelmap.jar` | exportér (9 kB) |
| `LevelMapLauncher.java` | celý zdrojový kód exportéru |
| `Wegstr.cfg` | upravený konfigurační soubor pro Wegstr 3.2.0 Windows x64 |
| `levelmap-view.html` | offline prohlížeč mapy nad G-kódem |
| `check_levelmap.py` | kontrola CSV v příkazové řádce (Python 3.8+) |
| `sample_levelmap_relayshield_4mm.csv` | skutečné měření, deska ~87 × 72 mm, rastr 4 mm |
| `README-levelmap.md` | podrobný návod v angličtině |

## Jak to funguje

Exportér není Java agent (přibalený runtime nemá `java.instrument`). Jar se přidá na classpath a stane se hlavní třídou: spustí vlákno na pozadí a pak zavolá `com.cnc.wegstr.Wegstr.main`. Vlákno každých 500 ms reflexí čte mapy auto-levelu z `ProjectManager` (`com.cnc.wegstr.f.d`) – pouze čte. Když se mapa 10 s nezmění, zapíše CSV. Pokud cokoli selže, Wegstr běží normálně.

## Instalace

1. Ve složce `Wegstr\Windows x64\app\` zazálohujte `Wegstr.cfg` jako `Wegstr.cfg.bak`.
2. Zkopírujte tam `wegstr-levelmap.jar` a `Wegstr.cfg` z tohoto balíčku.
3. Spusťte Wegstr.

Změněné řádky v `Wegstr.cfg`:

```
app.classpath=$APPDIR\wegstr-levelmap.jar
app.mainclass=com.flajsman.wegstr.LevelMapLauncher
java-options=-Dwegstr.levelmap.settle=10000
```

Odinstalace: vrátit `Wegstr.cfg.bak`.

## Použití

1. Načtěte úlohu, nastavte nulu a spusťte auto-level.
2. Po dokončení je mapa v `%USERPROFILE%\WegstrLevelMaps\levelmap_latest.csv` (a kopie s časovým razítkem).
3. Otevřete `levelmap-view.html` v prohlížeči a přetáhněte do něj CSV a `.nc` soubor(y). Tlačítko **i** zobrazí nápovědu.

Kontrola, zda exportér běží: `Wegstr.exe -J-Dwegstr.levelmap.verbose=true` vypíše `[levelmap] exporter thread started` a `[levelmap] found ProjectManager`.

## Formát CSV

```
cell_i,cell_j,x_steps,y_steps,x_mm,y_mm,z_offset_steps,z_offset_mm
```

`cell_i` roste s X, `cell_j` roste s klesajícím Y. `x_mm`, `y_mm` jsou místa skutečného dotyku (první bod dráhy v buňce, ne střed buňky). `z_offset_mm` je korekce, kterou Wegstr přičítá k Z (kladná = nástroj jde nahoru), vztažená k prvnímu bodu.

## Prohlížeč

- **Smooth / Wegstr cells / Points** – interpolovaný povrch, konstantní korekce po buňkách, nebo jen body.
- **Remove best-fit plane** – odečte náklon desky, zbude jen prohnutí.
- **Flag neighbour jumps** – označí sousední buňky s rozdílem nad 50 µm (nastavitelné).
- Kolečko = zoom, tažení = posun, dvojklik = celý pohled.
