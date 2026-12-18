# GPU cost, domain and growth plan

Prepared 18 December 2026. GPU prices change often; check them again before acting.

## Summary

- Running 1,000–1,500 ns a day is cheapest on **Vast.ai RTX 3090**: about **$515–770 a month**
  (≈ 63,000–95,000 BDT).
- The same load on the current **Modal T4** would cost over **$4,000 a month**, more per 100 ns than
  the 1,000 BDT pack price.
- `mdlab.com` is taken; **`mdlabbd.com`** is available and matches the current `mdlab-bd` name.
- A custom domain does not need the site to move: it stays on Vercel and the domain is attached.

## 1. Assumptions

- Typical protein–ligand system of ~50,000 atoms with water and ions; 2 fs time step, PME, OpenMM.
- 1,000–1,500 ns a day in total from 10–15 users; 30 days a month (30,000–45,000 ns a month).
- 1 USD ≈ 123 BDT.
- Speeds are estimates scaled from published OpenMM benchmarks (DHFR 23.5k atoms, ApoA1 92k atoms).
  20–25k-atom systems run about twice as fast; 100k-atom systems about half as fast.
  A 4 fs time step with hydrogen mass repartitioning roughly doubles speed and halves cost.

## 2. Time for a 100 ns run

| GPU | ns/day (approx.) | Time for 100 ns |
|---|---|---|
| H100 | ~450 | ~5.5 h |
| RTX 4090 | ~400 | ~6 h |
| A100 | ~350 | ~7 h |
| RTX 3090 | ~280 | ~8.5 h |
| L4 | ~180 | ~13 h |
| T4 (current, Modal) | ~100 | ~24 h |

One GPU runs one job at a time. 1,500 ns a day needs 3–4 RTX 4090s, 4–6 RTX 3090s or 10–15 T4s.

## 3. Monthly cost by provider

| Provider, GPU | Per hour | GPU-hours / month | USD / month | BDT / month |
|---|---|---|---|---|
| Vast.ai, RTX 3090 | ~$0.20 | 2,570–3,860 | $515–770 | 63k–95k |
| Vast.ai, RTX 4090 | ~$0.50 | 1,800–2,700 | $900–1,350 | 1.1–1.7 lakh |
| RunPod, RTX 3090 | $0.50 | 2,570–3,860 | $1,285–1,930 | 1.6–2.4 lakh |
| RunPod, RTX 4090 | $0.89 | 1,800–2,700 | $1,600–2,400 | 2–3 lakh |
| Modal, L4 (with CPU) | ~$0.84 | 4,000–6,000 | $3,400–5,000 | 4.2–6.2 lakh |
| Modal, T4 (with CPU) | ~$0.64 | 7,200–10,800 | $4,600–6,900 | 5.7–8.5 lakh |
| Modal, A100 40GB | $2.19 | 2,060–3,090 | $4,500–6,770 | 5.5–8.3 lakh |
| Google Cloud, T4 (with VM) | ~$0.55 | 7,200–10,800 | ~$4,000–5,900 | ~4.9–7.3 lakh |

- Vast.ai prices are set by individual hosts and change hourly (figures from mid-November 2026). Cheap hosts can
  disappear, so runs should be able to resume from a checkpoint.
- RunPod is more stable but costs more.
- Modal bills per second of use and gives $30 free credit a month on the Starter plan: good for low volume,
  expensive at high volume.
- Google Cloud spot prices can be 60–91% lower but instances can be stopped at any time.

## 4. Against the selling price

Pack: 100 ns for 1,000 BDT (700 BDT first time).

| Where it runs | Real cost of 100 ns | Margin on a 1,000 BDT pack |
|---|---|---|
| Vast.ai, RTX 3090 | ~$1.7 (~210 BDT) | ~790 BDT |
| Vast.ai, RTX 4090 | ~$3.0 (~370 BDT) | ~630 BDT |
| RunPod, RTX 4090 | ~$5.3 (~660 BDT) | ~340 BDT |
| Modal, L4 | ~$11 (~1,360 BDT) | loss |
| Modal, T4 | ~$15 (~1,900 BDT) | loss |

The free 25 ns per user is also a cost that paid packs must cover.

## 5. Recommended path

1. **Now, few users:** university GPU as the main worker, Modal free credit as backup.
2. **A few hundred ns a day:** add an RTX 3090 or 4090 worker on Vast.ai or RunPod.
3. **1,000–1,500 ns a day:** 3–4 RTX 4090s or 4–6 RTX 3090s on Vast.ai, or a monthly dedicated GPU server.
4. **Always:** use a 4 fs time step (HMR) to roughly halve cost.

## 6. Domain

Availability on 18 December 2026:

- Taken: `mdlab.com`, `mdlab.io`, `mdlab.app`
- Available: `mdlabbd.com`, `mdlab-bd.com`, `mdlabbd.org`, `mdlab.bio`, `mdlab.science`

Preferred: **`mdlabbd.com`**. Check again before buying.

| Registrar | First year (.com) | Renewal |
|---|---|---|
| Cloudflare | $11.17 | $11.17 |
| Porkbun | $11.81 | $11.81 |
| Namecheap | $11.58 | $20.18 |
| GoDaddy | $13.19 | $23.19 |

Connecting it: buy the domain → Vercel → md-lab → Settings → Domains → add `mdlabbd.com` and
`www.mdlabbd.com` → copy the DNS records Vercel shows into the registrar → update `MDLAB_PUBLIC_URL` and the
worker's `MDLAB_SERVER`. Vercel issues the HTTPS certificate for free.

Optional: Cloudflare Email Routing can forward `contact@mdlabbd.com` to the project Gmail for free.

## 7. Yearly fixed costs (excluding GPU)

- Domain: ~$11–12 a year.
- Vercel Pro (needed before selling, since Hobby is for non-commercial use): $20 a month, $240 a year.
