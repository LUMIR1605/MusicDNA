# LUMÍR MUSIC DNA • lokalne badanie

Uruchamiaj z katalogu projektu w Pythonie 3.11+ z NumPy. Test integracji starszego importu wymaga też FFmpeg, jsonschema i pytest. Tryb badania działa samodzielnie, bez uruchamiania starszych skryptów. Używaj lokalnych plików WAV PCM16 mono lub stereo, 16–48 kHz, od 1 do 600 sekund. Nie używaj udziałów sieciowych ani folderów synchronizowanych. Na komputerze z kopią roboczą można zastąpić `python lumir_lab.py` poleceniem `LAB.bat`, jeśli lokalny skrót jest dostępny.

```
python lumir_lab.py add mix.wav
python lumir_lab.py add mix.wav --stem vocal.wav
python lumir_lab.py list
python lumir_lab.py show ID
python lumir_lab.py rate ID P0001 T0 pop 25-34 1 4 5 6 3 4
python lumir_lab.py compare ID ID2
python -m pytest -q tests/test_lumir_lab.py
```

Zastąp ID i ID2 identyfikatorami zwróconymi przez add. W bazie local-data/study.sqlite3 pozostają karty i oceny. Identyfikator zależy od SHA-256 plików i wersji algorytmu. Zmiana metadanych pliku też może zmienić ID. Nie udostępniaj bazy, skrótów ani wydruków z badań. Baza nie jest szyfrowana.

## Voice DNA

Podaj osobno wyizolowany, jednogłosowy wokal do tej samej wersji nagrania. Program nie weryfikuje izolacji, zgodności ani tożsamości. Bez ścieżki lub przy słabej okresowości zwraca unavailable. Wynik uncertain obejmuje percentyle F0 (5, 50, 95), medianę bezwzględnego kroku w centach co około 10 ms, RMS, przybliżenie HNR z autokorelacji i udziały energii poniżej 500 Hz, 500–2500 Hz oraz powyżej. Ramki 50 ms po zsumowaniu do mono mogą gubić przeciwfazę. Pauzy od 250 ms rozdzielają potencjalne frazy. Kandydat vibrato wymaga stabilnego okna 2 s i dominacji modulacji 4–8 Hz. Rozpiętość to P95 minus P5, amplituda to jej połowa. Możliwe błędy oktawy i wpływ efektów.

## Emotion DNA

Każdy pełny odcinek 1 s daje RMS i trzy poziomy pasm w dBFS z granicami 150 oraz 2000 Hz, z uśrednieniem mocy kanałów. Dolna granica wynosi −120 dBFS. Kontrast to P90 minus P10. Wycofanie i powrót basu wyznacza przekroczenie progu 10 dB poniżej P80 dołu. Puls to maksimum znormalizowanej autokorelacji przyrostów RMS dla opóźnień 0,30–1 s. Dla sekcji 8 s pokazano początek, początek najbliższej wcześniejszej sekcji i średnią bezwzględną różnicę pasm w dB. Najgłośniejsza sekunda przy kontraście ponad 3 dB jest kandydatem na kulminację. To heurystyki sygnałowe bez wnioskowania o emocjach czy zaskoczeniu harmonicznym.

## Discovery

Za zgodą słuchacza użyj losowego kodu P i 4–8 cyfr. Zachowaj kod w kolejnych pomiarach. T0 oznacza ocenę bezpośrednią, T24 po 24 godzinach, T7 po 7 dniach. Terminy kontroluje badacz. Dalej wpisz gatunek bez spacji, przedział wieku (18-24, 25-34, 35-49, 50+ lub unknown), liczbę dotychczasowych ekspozycji i pięć niezależnych ocen od 1 do 7 w kolejności siła emocji, groove, przyjemność, pamięć, chęć powrotu. Nie wpisuj nazwisk. Powtórny zapis dla tej samej karty, osoby i terminu jest blokowany.

Porównuj te same grupy i terminy. Wynik podaje średnią, liczebność i błąd standardowy średniej przy co najmniej dwóch osobach. Brak danych pozostaje brakiem. Analiza opisowa nie uwzględnia zależności między terminami ani doboru próby. Nie ma prognozy sukcesu.
