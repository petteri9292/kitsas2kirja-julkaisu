# Kitsas2Kirja

Siirrä Kitsaan **viimeisin kirjattu tilikausi ja sen alkusaldot** uuteen Kirja-tiedostoon. Muunnin toimii omalla koneellasi. Se lukee suljetun `.kitsas`-tiedoston kopiota ja tallentaa yhden uuden `.kirja`-tiedoston vasta tarkistusten jälkeen.

Jos Kitsaassa on kaksi kokonaista tilikautta ja kolmannesta kuusi kuukautta, Kirjaan tulee kolmas tilikausi, sen avaussaldot ja kuuden kuukauden kirjaukset liitteineen. Aiempien vuosien tositteet, kuitit ja tilinpäätökset säilyvät Kitsaassa.

## Aloita Windowsissa

1. Pura ohjelman ZIP-paketti. Tarvitset Pythonin 3.11 tai uudemman. Ikkuna käyttää Pythonin mukana toimitettavaa Tkinteriä. Muunnin ei tarvitse erillisiä Python-kirjastoja.
2. Lataa [Kirjan Windows x64 -paketti 0.27.0](https://github.com/codemasteroy/kirja/releases/tag/v0.27.0). Pura siitä `kirja.exe` muuntimen `tools`-kansioon nimellä `kirja-0.27.0.exe`. Työpöytäsovelluksen tiedosto on eri ohjelma. Lähteen voi tarkistaa ilman Kirjan komentorivityökalua.
3. Sulje Kitsas, säilytä alkuperäinen aineisto ja tee kirjanpidosta kopio. Käytä yksityistä paikallista kansiota, jossa on tilaa myös väliaikaisille tiedostoille. Jos lähteellä on keskeneräinen tapahtumaloki, sulje Kitsas ja tee uusi ehjä kopio. Älä poista lokitiedostoja käsin.
4. Avaa `Muunna.cmd`, valitse kopio ja anna uusi kohdenimi. Paina **Tarkista lähde**. Varmista, että tilikausi ja viimeinen kirjauspäivä ovat oikein.
5. Paina **Tarkista ja muunna**. Jos ohjelma näyttää huomautuksia, lue ne ja valitse **Jatka muunnosta** tai **Peruuta**. Ilman huomautuksia muunnos jatkuu automaattisesti.
6. Avaa valmis tiedosto Kirjassa. Tarkista avaussaldot, viimeinen kirjauspäivä, yritystiedot, kausilukitukset ja uusien kirjausten ALV-oletukset. Kitsaan ryhmittely löytyy Kirjan omista raporttipohjista nimellä **Kitsas – tase ja tulos**.

## Komentorivi

Aja komennot ohjelman kansiosta. Pelkkä lähdetiedosto käynnistää esitarkistuksen.

```powershell
python -m kitsas2kirja yritys.kitsas --analyze
python -m kitsas2kirja yritys.kitsas -o yritys.kirja
python -m kitsas2kirja yritys.kitsas --verify-transfer yritys.kirja
```

- `-o` luo uuden tiedoston. Samanniminen tiedosto tai sen SQLite-sivutiedosto estää tallennuksen.
- `--verify-transfer` vertaa suljettua, juuri muunnettua tiedostoa alkuperäiseen lähdekopioon. Tee vertailu ennen kuin lisäät tai muokkaat kirjauksia Kirjassa.
- `--yes` hyväksyy huomautukset etukäteen. Käytä sitä automaatiossa, kun olet tarkistanut aineiston. Teknisiä virheitä ei voi ohittaa. Paluukoodi 0 tarkoittaa onnistumista, 1 peruutusta tai puuttuvaa hyväksyntää ja 2 virhettä.
- `--cli` tai ympäristömuuttuja `KIRJA_CLI` valitsee Kirjan komentorivityökalun. Ohjelma tarkistaa oman `tools`-kansion Windows-työkalun SHA-256-tiivisteen. Varmista muualta valitun ohjelman luotettavuus itse.

## Miten muunnos toimii

```mermaid
flowchart TD
    A["Suljettu Kitsas-kopio"] --> B["Tarkista eheys, tilikartta ja tositteet"]
    B --> C["Valitse viimeisimmän kirjatun tositteen tilikausi"]
    C --> D["Aiemmat kaudet · laske taseen alkusaldot"]
    C --> E["Valittu kausi · poimi tositteet, viennit ja liitteet"]
    D --> F["Muodosta avaustosite, jos saldoja jää"]
    E --> G["Täydennä ostojen selitteet ja kohdista ALV"]
    F --> H["Näytä siirrettävä kausi ja huomautukset"]
    G --> H
    H --> I["Kirja vahvistaa kirjaukset väliaikaiseen tiedostoon"]
    I --> J{"Täsmäävätkö kirjaukset, raportit ja liitteet?"}
    J -->|Kyllä| K["Tallenna yksi uusi .kirja-tiedosto"]
    J -->|Ei| L["Keskeytä ilman kohdetiedostoa"]
```

### Tilikausi ja avaus

Ohjelma käyttää Kitsaan tilikausien alku- ja loppupäiviä. Tilikausi voi alkaa kesken kalenterivuoden. Valinnan ratkaisee viimeinen **kirjattu tosite**. Tulevan kauden luonnokset, poistetut tositteet ja tyhjäksi perustettu seuraava kausi eivät siirrä valintaa eteenpäin. Jos kirjauksia ei ole lainkaan, esitarkistus näyttää viimeisen perustetun kauden.

Kunkin tasetilin aiemmat debet- ja kreditviennit lasketaan yhteen etumerkkeineen. Aiempien kausien tulokset lisätään tilikartan edellisten tilikausien tulostilille (`BE`). Jokaisesta nollasta poikkeavasta alkusaldosta syntyy yksi vienti kauden ensimmäiselle päivälle. Avaus ei kasvata uuden kauden tulosta eikä ALV:tä. Jos avattavia saldoja ei ole, ylimääräistä tositetta ei synny.

### Tositteet ja toimittajat

Kirja numeroi tositteet MU-sarjaan. Alkuperäinen viite säilyy. Puuttuvan viitteen tilalle tulee Kitsaan tositetunniste. Viennit säilyttävät järjestyksensä, tilinsä, puolensa ja summansa.

Ostotositteen ja sen vientien selitteisiin lisätään toimittaja, esimerkiksi **Toimistotarvikkeet – Esimerkki Oy**. Nimi luetaan Kitsaan kumppanirekisteristä tositteen ja vientien tunnisteilla. Ohjelma käsittelee menot, saapuneet verkkolaskut, kululaskut ja yksiselitteiset ostovelkojen maksut. Jos nimi on jo selitteessä, se säilyy kerran. Puuttuva tai ristiriitainen tunniste jättää selitteen ennalleen ja näkyy huomautuksissa. Myyntien asiakasnimiä ei lisätä tällä säännöllä.

### Tarkistukset ja rajat

| Kohde | Käsittely |
| --- | --- |
| Tuetut versiot | Paikallinen Kitsas, Yritys-tilikartta ja testattu tietokantarakenne (`KpVersio 24`). Kirja CLI 0.27.0 tai 0.23.3. |
| Tilit ja saldot | Koko tilikartta otsikoineen, tilikohtaiset alkusaldot, kauden debet- ja kreditviennit sekä loppusaldot tarkistetaan sentilleen. |
| ALV | Kotimaiset nettokirjaukset 11/111 ja 21/221 sekä hyvitykset verokannoilla 10, 13,5, 14, 24 ja 25,5 %. Koodi 19 käsitellään nollaverokannan myyntinä. Puhdas tilitys 9100/901 ei synnytä uutta veroa. Epäselvä pari tai tuen ulkopuolinen kauden verokoodi keskeyttää siirron. |
| Raportit | Kirjan pääkirjaa, tuloslaskelmaa, tasetta ja ALV-laskelmia verrataan lähteestä laskettuihin lukuihin. ALV tarkistetaan koko kaudelta ja jokaiselta kirjauskuukaudelta. |
| Liitteet | Kirjattujen tositteiden PDF-, JPEG- ja PNG-liitteet tarkistetaan sisällön ja tositelinkin perusteella. Vanhojen kausien liitteet ja erillinen tilinpäätösarkisto jäävät Kitsaaseen. |
| Jatkoseuranta | Rahaviennit siirtyvät. Reskontran maksukohdistukset, tase-erälinkit, poisto- ja jaksotussuunnitelmat, kumppanirekisteri, budjetit, palkkojen lisätiedot, kohdennukset ja lukitukset jäävät Kitsaaseen. Selvitä keskeneräisten erien jatkoseuranta ennen vaihtoa. |

Ohjelma lukee valmiin tiedoston vielä kerran ja vertaa sitä lähteeseen ennen tallennusta. Tarkistukset osoittavat tietojen vastaavuuden tuetussa siirrossa. Ne eivät vahvista alkuperäisen kirjanpidon oikeellisuutta tai täydellisyyttä. **Säilytä alkuperäinen Kitsas-aineisto ja sen asiakirjat.**

## Lisenssi

Kitsas2Kirja on julkaistu [0BSD-lisenssillä](LICENSE). Saat käyttää, kopioida, muokata ja jakaa ohjelmaa myös kaupallisesti. Lisenssi ei edellytä tekijän mainitsemista, lisenssitekstin säilyttämistä tai muutosten julkaisemista. Ohjelma toimitetaan ilman takuuta.

Kitsaalla ja Kirjalla on omat lisenssinsä. Muuntimen lisenssi ei koske sillä käsiteltävää kirjanpitoaineistoa.
