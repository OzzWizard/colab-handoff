# colab-handoff

[English](README.md)

Colab'ın web arayüzünde bir ekran kartı açarsın, terminaline devredersin. Araç yereldeki komutunu orada çalıştırır, çıktı dosyalarını indirir ve makineyi senin yerine kapatır. Windows'ta çalışır.

```powershell
colab-handoff run --adopt UÇ_NOKTA --upload . --download "out/**" -- python train.py
```

> **Durum: erken sürüm.** Şimdiye kadar gerçek Colab'da bir deneme geçti: Windows 11'den devralınan T4 ile (25 Aralık 2026) kurulum, CUDA işi, iş sürerken inen çıktılar, 60 MB'lık dosya ve kapatma 2,5 dakikada tamamlandı. Saatler süren işler, diğer ekran kartları ve `--gpu` gerçek Colab'da denenmedi. Test paketi sahte bir Colab kullanır.

## Neden

- Resmî [Colab CLI](https://github.com/googlecolab/google-colab-cli) yalnız Linux ve macOS destekliyor. Bu araç onu senin yerine WSL içinde çalıştırır.
- CLI'ın ekran kartı istekleri [sık sık HTTP 503 veriyor](https://github.com/googlecolab/google-colab-cli/issues/282), web arayüzü ise aynı kartı verebiliyor. Kartı tarayıcıda alırsın, gerisini araç devralır.
- Açık unutulan makine birim harcar. Araç iş başarıyla bitince, hata çıkınca ve Ctrl+C'ye basınca makineyi kapatır, gerçekten kapandığını sunucudan kontrol eder. Doğrulayamazsa bunu söyler ve hata koduyla çıkar.

Masaüstü uygulaması istiyorsan [colab-playground](https://github.com/scarletkc/colab-playground)'a bak. Linux veya macOS'ta [mighty-colab](https://github.com/danbarua/mighty-colab) da web'de açılan makineyi devralır ve yapay zekâ ajanları için tasarlanmıştır.

## Kurulum

Python 3.11 veya üstü, Windows'ta ayrıca WSL 2 gerekir. WSL yoksa yönetici PowerShell'de `wsl --install -d Ubuntu-24.04` çalıştır.

1. Resmî CLI'ı kur. Windows'ta Başlat menüsünden **Ubuntu**'yu aç ve bu adımı orada yap:

   ```bash
   sudo apt-get update && sudo apt-get install -y pipx
   pipx install google-colab-cli==0.8.1
   pipx inject google-colab-cli keyrings.alt
   ```

2. Bir kez [Colab'a giriş yap](#colaba-giriş-yapma).

3. Bu aracı deponun klonundan, doğrudan Windows'a kur:

   ```powershell
   py -3 -m pip install .
   ```

4. Bağlantıyı dene: `colab-handoff check`

CLI varsayılan WSL dağıtımında kurulu değilse `COLAB_HANDOFF_WSL` ortam değişkenine doğru dağıtımın adını yaz.

### Colab'a giriş yapma

Giriş resmî CLI'a aittir. Bu yüzden Windows'ta PowerShell'de değil, Ubuntu penceresinde yapılır. Bir kez yapman yeterli, sonraki komutlar aynı girişi kullanır.

1. Ubuntu'da `~/.local/bin/colab usage` çalıştır. Uzun bir Google bağlantısı yazar.
2. Bağlantıyı herhangi bir tarayıcıda aç ve **Colab'da kullandığın Google hesabını** seç.
3. İzin ekranında **Colab iznini işaretle**, sonra onayla.
4. Google bir yetkilendirme kodu gösterir. Kodu kopyala, Ubuntu penceresindeki `Enter the authorization code:` satırına yapıştır (sağ tık veya Ctrl+Shift+V) ve Enter'a bas. Bu kodu kimseyle paylaşma.
5. Komut işlem birimi bakiyeni yazar. Giriş tamamdır.

WSL'de sistem anahtarlığı olmadığı için `keyrings.alt` giriş bilgisini Ubuntu kullanıcı klasöründe **şifresiz** saklar. Silmek için `~/.local/bin/colab logout` çalıştır.

Sorun çıkarsa:

- **İzin hatası (401, 403, Unauthorized):** Büyük ihtimalle Colab izni işaretlenmemiştir. `~/.local/bin/colab logout` çalıştır, sonra yeniden giriş yap.
- **Açtığın makine listede görünmüyor:** Tarayıcıdaki defter ile CLI farklı Google hesaplarında olabilir. `~/.local/bin/colab whoami` CLI'ın hesabını gösterir. Değiştirmek için çıkış yapıp diğer hesapla gir.
- **Her seferinde giriş istiyor:** Giriş bilgisi kaydedilememiştir. Ubuntu'da `pipx inject google-colab-cli keyrings.alt` çalıştır ve bir kez daha giriş yap.

## Kullanım

**Web'de açtığın ekran kartıyla**

1. [Colab](https://colab.research.google.com)'da boş bir defter aç, ekran kartını seç, Bağlan'a bas. Sekmeyi açık tut.
2. `colab-handoff run --adopt` devralabileceğin makineleri listeler. Hiçbirini kendiliğinden seçmez.
3. Komutu bu kez uç nokta ve çalıştırmak istediğin işle birlikte yaz. **O makine sonunda kapatılır**, bu yüzden içinde başka işin olan bir defteri kullanma.

**Yeni makineyle**, CLI makine alabiliyorsa: `--adopt` yerine `--gpu T4` yaz. Diğer değerler `L4`, `G4`, `A100`, `H100` ve ekran kartsız makine için `none`.

| Seçenek | Anlamı |
| --- | --- |
| `--upload YOL` | Gönderilecek dosya veya klasör. Birden çok kez yazılabilir. Bulunduğun klasörün içinde olmalı |
| `--download KALIP` | Geri getirilecek çıktılar. Birden çok kez yazılabilir. `*` tek klasörde kalır, `**` alt klasörlere de iner, klasör adı o klasörün tamamı demektir |
| `--setup "KOMUT"` | Önce çalışacak kabuk komutu, örneğin `pip install -r requirements.txt` |
| `--time-limit DAKİKA` | Komutu bu süre dolunca durdurur |
| `--stall SANİYE` | Bu süre boyunca ekrana yazı veya yeni dosya gelmezse durdurur. Varsayılan 3600, `0` kapatır |
| `--min-units N` | Bakiye bu kadar birimin altındaysa başlamaz |
| `--overwrite` | Çıktılar, içeriği farklı olan yerel dosyaların üstüne yazabilir |
| `--dry-run` | Yalnız nelerin gönderileceğini listeler |

`--` işaretinden sonraki her şey çalıştırılacak komuttur. Birden çok kelime olduğu gibi aktarılır. Tırnak içindeki tek bir metin `bash` ile çalışır, yani `-- "make && ./a.out"` yazabilirsin.

Çıkış kodu senin komutunun kodudur. `125`, aracın kendisinin hata verdiğini, makinenin kapandığını doğrulayamadığını veya bir `--download` kalıbına uyan dosya bulunmadığını gösterir. `130`, işi senin durdurduğunu gösterir.

Terminal penceresi kapandıysa veya bilgisayarın elektriği kesildiyse aynı klasörde `colab-handoff stop` çalıştır.

## Yapay zekâ ajanıyla kullanım

Terminal komutu çalıştırabilen her ajan, örneğin Claude Code veya Codex, bu aracı kullanabilir. Ekran kartını Colab'da sen açarsın, gerisini ajan yapar: "train.py dosyasını Colab'daki T4'ümde çalıştır, kayıt noktalarını geri getir."

[skills/colab-handoff/SKILL.md](skills/colab-handoff/SKILL.md) ajana bunu güvenle nasıl yapacağını anlatır: makineyi devralmadan önce sormak, gönderilecek dosyalarda gizli bilgi aramak, uzun işi arka planda çalıştırmak ve sonunda makinenin kapandığından emin olmak. Kılavuz İngilizcedir, ajanla Türkçe konuşabilirsin.

- **Claude Code:** `skills/colab-handoff` klasörünü projendeki `.claude/skills/` içine, bütün projelerde kullanmak için `~/.claude/skills/` içine kopyala.
- **Diğer ajanlar:** Klasörü ajanın kendi beceri klasörüne kopyala veya ajana önce bu dosyayı okumasını söyle.

Bunlar talimattır, teknik bir engel değildir. Ajan senin verdiğin izinlerle çalışır ve dosyaların Google'ın makinesine gider. Ajan oturumu iş sırasında koparsa `colab-handoff check` komutunu kendin çalıştır.

## Bilmen gerekenler

- **Dosyalar yolunu korur.** Colab'daki `out/a.png` burada da `out/a.png` olur. Biten dosyalar komut sürerken inmeye başlar, her biri SHA-256 ile kontrol edilir. Gönderdiğin ve değişmeyen dosyalar geri inmez. `.git`, `.venv`, `venv`, `node_modules` ve `__pycache__` içindeki veya bağlantılı klasörlerin arkasındaki çıktılar da inmez. Araç, `__pycache__` dışında bu klasörleri sonda adıyla bildirir.
- **Yerel dosyaların korunur.** Bir çıktı, bu aracın yazmadığı veya göndermediği bir yerel dosyanın yerine geçecekse `.handoff/conflicts/` içine konur.
- **Ctrl+C inen dosyaları korur**, ama hâlâ makinede olan çıktılar kaybolur. Her şeyi teslim eden temiz bir durdurma için `--time-limit` kullan.
- **Kaldığı yerden sürdürme özelliği yoktur.** Bir işi sürdürmek için önceki çıktıları da gönder, komutun var olanları atlasın.
- **Klasörlerden gönderilmeyenler:** `.git`, `.venv`, `venv`, `node_modules`, `__pycache__` ve adı `.env` ile başlayan her dosya ve klasör. Araç diğer gizli dosyaları tanımaz, `--dry-run` ile kontrol et. Bir `.env` dosyası gerçekten gerekiyorsa adını `--upload` ile açıkça yaz. Gönderdiğin her şey Google'ın makinesine gider.
- **Bu bilgisayar iş sırasında kapanırsa** makine komutu bitirmeyi ve yaklaşık 15 dakika sonra kendini kapatmayı dener. Bu, gerçek Colab'da sınanmadı, o yüzden ilk fırsatta `colab-handoff stop` çalıştır. İndirilmemiş çıktılar kaybolur.
- Büyük aktarımlar yavaştır, çünkü CLI dosyaları küçük kodlanmış parçalar hâlinde taşır. Büyük veri setlerini `--setup` içinde doğrudan makineye, hiçbir `--download` kalıbına uymayan bir klasöre indir. Yoksa sana geri gönderilirler.

## Sınırlar ve riskler

Devralma, google-colab-cli'ın iç yapısını kullanır. 0.8.1 sürümüne göre yazıldı, herhangi bir güncellemeyle bozulabilir. Google'ın bunu destekleyip desteklemediği [açık bir soru](https://github.com/googlecolab/google-colab-cli/discussions/49). Planının nelere izin verdiğini [Colab SSS](https://research.google.com/colaboratory/faq.html) sayfasından oku. Bu proje Google ile bağlantılı değildir.

## Testler

```powershell
py -3 tests/run_parallel.py
```

Testler sahte bir `colab` komutu kullanır, hesap, internet veya birim gerekmez. Birkaç test `bash` veya Linux sinyalleri istediği için Windows'ta atlanır.

## Lisans

[MIT](LICENSE)
