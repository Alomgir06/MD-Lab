"""Automatic trajectory analysis for MD Lab.

Works on any engine's output as long as the results folder holds
  topology_solute.pdb + trajectory_solute.xtc   (protein, or protein + ligand residue LIG)
  production_log.csv                            (optional: energies, temperature, density)
  mmgbsa.csv                                    (optional: per-frame MM-GBSA from the OpenMM pipeline)

Every analysis runs on its own, so one failure never removes the others. Figures are
300 dpi PNGs; every figure has a CSV with its numbers. A figures.json manifest tells the
website what to show, and report.pdf collects all figures in one file.
"""
from __future__ import annotations

import csv
import json
import os
import traceback

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import mdtraj as md  # noqa: E402
import numpy as np  # noqa: E402

DPI = 300
VECTOR_FORMATS = ("pdf", "svg", "eps")
KT_300 = 2.494  # kJ/mol at 300 K
C1, C2, C3, C4 = "#0d9488", "#f59e0b", "#6366f1", "#e11d48"
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 9, "axes.titlesize": 10.5, "axes.titleweight": "bold",
    "axes.titlelocation": "left", "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none", "grid.alpha": 0.22, "axes.edgecolor": "#334155", "axes.labelcolor": "#0f172a",
    "xtick.color": "#334155", "ytick.color": "#334155", "legend.frameon": False,
})


class Figs:
    def __init__(self, root, log):
        self.root, self.log, self.items = root, log, []

    def path(self, name):
        return os.path.join(self.root, name)

    def save(self, fig, name, title, group, caption, csv_name=None):
        fig.savefig(self.path(name), dpi=DPI, bbox_inches="tight")
        # Vector copies for journals (any size, sharp text): PDF, SVG and EPS.
        stem = name.rsplit(".", 1)[0]
        for ext in VECTOR_FORMATS:
            try:
                fig.savefig(self.path(f"{stem}.{ext}"), bbox_inches="tight")
            except Exception as e:  # one format failing must not lose the figure
                self.log(f"Could not save {stem}.{ext}: {e}")
        plt.close(fig)
        self.items.append({"file": name, "title": title, "group": group, "caption": caption,
                           "data": csv_name})

    def run(self, label, fn, *a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:  # keep going: each analysis is independent
            self.log(f"Analysis '{label}' skipped: {type(e).__name__}: {e}")
            traceback.print_exc()
            plt.close("all")
            return None


def _csv(path, header, cols):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for row in zip(*cols):
            w.writerow([f"{v:.6g}" if isinstance(v, (float, np.floating)) else v for v in row])


def _matrix_csv(path, labels, mat):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow([""] + list(labels))
        for lab, row in zip(labels, mat):
            w.writerow([lab] + [f"{v:.4g}" for v in row])


def _series(F, name, x, ys, labels, xlabel, ylabel, title, group, caption, csv_header, smooth=True):
    fig, ax = plt.subplots(figsize=(6.4, 3.2))
    cols = [C1, C2, C3, C4]
    x = np.asarray(x, float)
    for i, y in enumerate(ys):
        y = np.asarray(y, float)
        lab = labels[i] if labels else None
        if smooth and len(y) > 30:
            ax.plot(x, y, lw=0.6, color=cols[i % 4], alpha=0.35)
            w = max(3, len(y) // 40)
            ys_ = np.convolve(y, np.ones(w) / w, mode="valid")
            ax.plot(x[w - 1:], ys_, lw=1.6, color=cols[i % 4], label=lab)
        else:
            ax.plot(x, y, lw=1.4, color=cols[i % 4], label=lab)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    if labels and len(ys) > 1:
        ax.legend(fontsize=8)
    csv_name = name.replace(".png", ".csv")
    _csv(F.path(csv_name), csv_header, [x] + [np.asarray(y) for y in ys])
    F.save(fig, name, title, group, caption, csv_name)


def _subsample(traj, n_max):
    stride = max(1, int(np.ceil(traj.n_frames / n_max)))
    return traj[::stride], stride


def _res_ticks(ax, resid):
    step = max(1, len(resid) // 12)
    ax.set_xticks(np.arange(len(resid))[::step])
    ax.set_xticklabels(np.asarray(resid)[::step])


# --------------------------------------------------------------------------- analyses
def a_rmsd(F, traj, t, bb, out):
    rmsd = md.rmsd(traj, traj, 0, atom_indices=bb) * 10
    out["rmsd_mean_A"] = float(rmsd.mean())
    out["rmsd_last_A"] = float(rmsd[-1])
    _series(F, "rmsd.png", t, [rmsd], None, "Time (ns)", "RMSD (Å)", "Backbone RMSD", "Stability",
            "Deviation of the backbone from the starting structure after fitting. A plateau means the protein has settled.",
            ["time_ns", "backbone_rmsd_A"])
    return rmsd


def a_rmsf(F, traj, ca, out):
    rmsf = md.rmsf(traj, traj, 0, atom_indices=ca) * 10
    resid = np.array([traj.topology.atom(i).residue.resSeq for i in ca])
    fig, ax = plt.subplots(figsize=(6.4, 3.2))
    ax.fill_between(np.arange(len(rmsf)), rmsf, color=C1, alpha=0.18)
    ax.plot(np.arange(len(rmsf)), rmsf, color=C1, lw=1.4)
    _res_ticks(ax, resid)
    ax.set_xlabel("Residue")
    ax.set_ylabel("RMSF (Å)")
    ax.set_title("Cα RMSF per residue")
    _csv(F.path("rmsf.csv"), ["residue", "ca_rmsf_A"], [resid, rmsf])
    F.save(fig, "rmsf.png", "Cα RMSF per residue", "Flexibility",
           "How much each residue moves around its average position. Peaks mark flexible loops and termini.", "rmsf.csv")
    out["rmsf_max_A"] = float(rmsf.max())


def a_rg(F, ptraj, t, out):
    rg = md.compute_rg(ptraj) * 10
    out["rg_mean_A"] = float(rg.mean())
    _series(F, "rg.png", t, [rg], None, "Time (ns)", "Rg (Å)", "Radius of gyration", "Stability",
            "Compactness of the protein. A steady Rg means the fold stays compact.", ["time_ns", "rg_A"])
    return rg


def a_sasa(F, ptraj, out):
    sub, _ = _subsample(ptraj, 250)
    total = (md.shrake_rupley(sub, mode="residue") * 100).sum(axis=1)  # Å^2
    out["sasa_mean_A2"] = float(total.mean())
    _series(F, "sasa.png", sub.time / 1000.0, [total], None, "Time (ns)", "SASA (Å²)",
            "Solvent accessible surface area", "Stability",
            "Protein surface exposed to water. Large drops or rises can mean folding, unfolding or burial.",
            ["time_ns", "sasa_A2"])


def a_hbonds(F, ptraj, t, out):
    n = np.array([len(h) for h in md.wernet_nilsson(ptraj)])
    out["hbonds_mean"] = float(n.mean())
    _series(F, "hbonds.png", t, [n], None, "Time (ns)", "Count", "Intra-protein hydrogen bonds", "Interactions",
            "Number of hydrogen bonds inside the protein in each frame.", ["time_ns", "intra_protein_hbonds"])


def a_rmsd2d(F, traj, bb):
    sub, _ = _subsample(traj, 300)
    mat = np.array([md.rmsd(sub, sub, i, atom_indices=bb) * 10 for i in range(sub.n_frames)])
    tt = sub.time / 1000.0
    fig, ax = plt.subplots(figsize=(4.6, 4.0))
    im = ax.imshow(mat, origin="lower", cmap="viridis", extent=[tt[0], tt[-1], tt[0], tt[-1]], aspect="auto")
    ax.set_xlabel("Time (ns)")
    ax.set_ylabel("Time (ns)")
    ax.set_title("Pairwise backbone RMSD")
    ax.grid(False)
    fig.colorbar(im, ax=ax, shrink=0.85, label="RMSD (Å)")
    _matrix_csv(F.path("rmsd2d.csv"), [f"{x:.4g}" for x in tt], mat)
    F.save(fig, "rmsd2d.png", "Pairwise backbone RMSD", "Conformations",
           "RMSD between every pair of frames. Square blocks on the diagonal are long-lived conformations.", "rmsd2d.csv")
    return sub, mat


def a_pca(F, traj, ca, out):
    sub, _ = _subsample(traj, 2000)
    sub = sub.atom_slice(ca)
    sub.superpose(sub, 0)
    X = sub.xyz.reshape(sub.n_frames, -1) * 10  # Å
    X = X - X.mean(axis=0)
    evals, evecs = np.linalg.eigh(np.cov(X, rowvar=False))
    order = np.argsort(evals)[::-1]
    evals, evecs = evals[order], evecs[:, order]
    frac = evals / evals.sum()
    proj = X @ evecs[:, :3]
    tt = sub.time / 1000.0
    out["pc1_variance_pct"] = float(frac[0] * 100)

    k = min(10, len(frac))
    fig, ax = plt.subplots(figsize=(4.6, 3.2))
    ax.bar(np.arange(1, k + 1), frac[:k] * 100, color=C3)
    ax.plot(np.arange(1, k + 1), np.cumsum(frac[:k]) * 100, color=C2, marker="o", ms=3, lw=1.4, label="Cumulative")
    ax.set_xlabel("Principal component")
    ax.set_ylabel("Variance (%)")
    ax.set_title("PCA: variance explained")
    ax.legend(fontsize=8)
    _csv(F.path("pca_variance.csv"), ["pc", "variance_pct", "cumulative_pct"],
         [np.arange(1, k + 1), frac[:k] * 100, np.cumsum(frac[:k]) * 100])
    F.save(fig, "pca_variance.png", "PCA: variance explained", "Conformations",
           "Share of the Cα motion captured by each principal component.", "pca_variance.csv")

    fig, ax = plt.subplots(figsize=(4.8, 4.0))
    sc = ax.scatter(proj[:, 0], proj[:, 1], c=tt, cmap="viridis", s=6, lw=0)
    ax.set_xlabel(f"PC1 ({frac[0] * 100:.1f}%)")
    ax.set_ylabel(f"PC2 ({frac[1] * 100:.1f}%)")
    ax.set_title("PCA projection (PC1 vs PC2)")
    fig.colorbar(sc, ax=ax, shrink=0.85, label="Time (ns)")
    _csv(F.path("pca_projection.csv"), ["time_ns", "pc1_A", "pc2_A", "pc3_A"], [tt, proj[:, 0], proj[:, 1], proj[:, 2]])
    F.save(fig, "pca_projection.png", "PCA projection (PC1 vs PC2)", "Conformations",
           "Each dot is one frame on the two main motions, coloured by time.", "pca_projection.csv")

    contrib = np.linalg.norm(evecs[:, 0].reshape(-1, 3), axis=1) ** 2
    resid = np.array([traj.topology.atom(i).residue.resSeq for i in ca])
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    ax.bar(np.arange(len(contrib)), contrib * 100, color=C1, width=1.0)
    _res_ticks(ax, resid)
    ax.set_xlabel("Residue")
    ax.set_ylabel("Contribution (%)")
    ax.set_title("Residue contribution to PC1")
    _csv(F.path("pc1_contribution.csv"), ["residue", "pc1_contribution_pct"], [resid, contrib * 100])
    F.save(fig, "pc1_contribution.png", "Residue contribution to PC1", "Conformations",
           "Which residues drive the dominant collective motion.", "pc1_contribution.csv")
    return proj


def _fel(F, x, y, xlabel, ylabel, name, title, caption):
    from scipy.ndimage import gaussian_filter
    bins = int(np.clip(np.sqrt(len(x)) * 1.2, 12, 40))
    pad = lambda v: (v.min() - 0.15 * np.ptp(v), v.max() + 0.15 * np.ptp(v))  # noqa: E731
    H, xe, ye = np.histogram2d(x, y, bins=bins, range=[pad(np.asarray(x)), pad(np.asarray(y))])
    H = gaussian_filter(H, 1.0)  # kernel smoothing so sparse sampling still gives readable basins
    H[H < H.max() * 1e-3] = 0
    P = H / H.sum()
    with np.errstate(divide="ignore"):
        G = -KT_300 * np.log(P)
    G[~np.isfinite(G)] = np.nan
    G -= np.nanmin(G)
    fig, ax = plt.subplots(figsize=(4.8, 4.0))
    xc, yc = (xe[:-1] + xe[1:]) / 2, (ye[:-1] + ye[1:]) / 2
    cf = ax.contourf(xc, yc, G.T, levels=20, cmap="Spectral_r")
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    ax.grid(False)
    fig.colorbar(cf, ax=ax, shrink=0.85, label="ΔG (kJ/mol)")
    csvn = name.replace(".png", ".csv")
    _matrix_csv(F.path(csvn), [f"{v:.4g}" for v in xc], np.nan_to_num(G, nan=-1))
    F.save(fig, name, title, "Free energy", caption, csvn)


def a_fel(F, proj, rmsd, rg):
    if proj is not None and len(proj) >= 20:
        _fel(F, proj[:, 0], proj[:, 1], "PC1 (Å)", "PC2 (Å)", "fel_pca.png", "Free energy landscape (PC1, PC2)",
             "Gibbs free energy from the population of states, ΔG = −kT ln P at 300 K. "
             "Blue basins are the most stable conformations (blank areas were never visited).")
    if rmsd is not None and rg is not None and len(rmsd) >= 20:
        n = min(len(rmsd), len(rg))
        _fel(F, rmsd[:n], rg[:n], "Backbone RMSD (Å)", "Rg (Å)", "fel_rmsd_rg.png",
             "Free energy landscape (RMSD, Rg)",
             "The same landscape on two intuitive coordinates: distance from the start and compactness.")


def a_dccm(F, traj, ca):
    sub, _ = _subsample(traj.atom_slice(ca), 2000)
    sub.superpose(sub, 0)
    d = sub.xyz * 10
    d = d - d.mean(axis=0)
    cov = np.einsum("tia,tja->ij", d, d) / len(d)
    norm = np.sqrt(np.diag(cov))
    C = cov / np.outer(norm, norm)
    resid = [traj.topology.atom(i).residue.resSeq for i in ca]
    fig, ax = plt.subplots(figsize=(4.8, 4.2))
    im = ax.imshow(C, origin="lower", cmap="RdBu_r", vmin=-1, vmax=1,
                   extent=[resid[0], resid[-1], resid[0], resid[-1]])
    ax.set_xlabel("Residue")
    ax.set_ylabel("Residue")
    ax.set_title("Dynamic cross-correlation (DCCM)")
    ax.grid(False)
    fig.colorbar(im, ax=ax, shrink=0.85, label="Correlation")
    _matrix_csv(F.path("dccm.csv"), resid, C)
    F.save(fig, "dccm.png", "Dynamic cross-correlation (DCCM)", "Flexibility",
           "Red: residues that move together. Blue: residues that move in opposite directions.", "dccm.csv")


def a_dssp(F, ptraj, out):
    from matplotlib.colors import ListedColormap
    from matplotlib.patches import Patch
    sub, _ = _subsample(ptraj, 1500)
    ss = md.compute_dssp(sub, simplified=True)
    M = np.vectorize(lambda s: {"H": 2, "E": 1}.get(s, 0))(ss)
    tt = sub.time / 1000.0
    resid = [r.resSeq for r in sub.topology.residues if r.is_protein]
    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    ax.imshow(M.T, origin="lower", aspect="auto", cmap=ListedColormap(["#e2e8f0", C2, C3]), vmin=0, vmax=2,
              interpolation="nearest", extent=[tt[0], tt[-1], resid[0], resid[-1]])
    ax.set_xlabel("Time (ns)")
    ax.set_ylabel("Residue")
    ax.set_title("Secondary structure over time (DSSP)")
    ax.grid(False)
    ax.legend(handles=[Patch(color=C3, label="Helix"), Patch(color=C2, label="Strand"),
                       Patch(color="#e2e8f0", label="Coil")], loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=8)
    with open(F.path("dssp.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_ns"] + resid)
        for t_, row in zip(tt, ss):
            w.writerow([f"{t_:.4g}"] + list(row))
    F.save(fig, "dssp.png", "Secondary structure over time (DSSP)", "Structure",
           "Helix, strand and coil assignment of every residue in every frame.", "dssp.csv")
    helix = (ss == "H").mean(axis=1) * 100
    strand = (ss == "E").mean(axis=1) * 100
    out["helix_pct"] = float(helix.mean())
    out["strand_pct"] = float(strand.mean())
    _series(F, "ss_content.png", tt, [helix, strand, 100 - helix - strand], ["Helix", "Strand", "Coil"],
            "Time (ns)", "Residues (%)", "Secondary structure content", "Structure",
            "Percentage of residues in helix, strand and coil over time.",
            ["time_ns", "helix_pct", "strand_pct", "coil_pct"])


def a_contacts(F, traj, ca):
    sub, _ = _subsample(traj, 500)
    pairs = np.array([(i, j) for a, i in enumerate(ca) for j in ca[a + 1:]])
    freq = ((md.compute_distances(sub, pairs) * 10) < 8.0).mean(axis=0)
    n = len(ca)
    M = np.zeros((n, n))
    M[np.triu_indices(n, 1)] = freq
    M = M + M.T + np.eye(n)
    resid = [traj.topology.atom(i).residue.resSeq for i in ca]
    fig, ax = plt.subplots(figsize=(4.8, 4.2))
    im = ax.imshow(M, origin="lower", cmap="magma_r", vmin=0, vmax=1,
                   extent=[resid[0], resid[-1], resid[0], resid[-1]])
    ax.set_xlabel("Residue")
    ax.set_ylabel("Residue")
    ax.set_title("Cα contact map (< 8 Å)")
    ax.grid(False)
    fig.colorbar(im, ax=ax, shrink=0.85, label="Contact frequency")
    _matrix_csv(F.path("contact_map.csv"), resid, M)
    F.save(fig, "contact_map.png", "Cα contact map (< 8 Å)", "Structure",
           "How often each pair of residues is in contact across the trajectory.", "contact_map.csv")


def a_clusters(F, sub, mat, out):
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import squareform
    D = (mat + mat.T) / 2
    np.fill_diagonal(D, 0)
    Z = linkage(squareform(D, checks=False), method="average")
    cutoff = max(1.0, float(np.median(D[np.triu_indices(len(D), 1)])) * 0.6)
    lab = fcluster(Z, t=cutoff, criterion="distance")
    ids, counts = np.unique(lab, return_counts=True)
    order = np.argsort(counts)[::-1]
    ids, counts = ids[order], counts[order]
    out["clusters"] = int(len(ids))
    top = min(8, len(ids))
    fig, ax = plt.subplots(figsize=(4.6, 3.2))
    ax.bar([f"C{i + 1}" for i in range(top)], counts[:top] / counts.sum() * 100, color=C1)
    ax.set_ylabel("Population (%)")
    ax.set_title(f"Conformational clusters (cutoff {cutoff:.1f} Å)")
    rows = []
    for rank, cid in enumerate(ids[:3]):
        members = np.where(lab == cid)[0]
        medoid = int(members[np.argmin(D[np.ix_(members, members)].sum(axis=1))])
        sub[medoid].save_pdb(F.path(f"cluster{rank + 1}_representative.pdb"))
        rows.append((f"C{rank + 1}", int(len(members)), float(len(members) / len(lab) * 100),
                     float(sub.time[medoid] / 1000)))
    _csv(F.path("clusters.csv"), ["cluster", "frames", "population_pct", "representative_time_ns"], list(zip(*rows)))
    F.save(fig, "clusters.png", "Conformational clusters", "Conformations",
           "Frames grouped by backbone RMSD. Representative structures of the top 3 clusters are in the downloads.",
           "clusters.csv")


def a_ligand(F, traj, t, out):
    top = traj.topology
    lig = top.select("resname LIG")
    lig_heavy = top.select("resname LIG and not element H")
    prot_heavy = top.select("protein and not element H")
    if not len(lig_heavy):
        F.log("No residue named LIG found: ligand analyses skipped")
        return
    lrmsd = np.sqrt(((traj.xyz[:, lig_heavy] - traj.xyz[0, lig_heavy]) ** 2).sum(-1).mean(-1)) * 10
    pairs = top.select_pairs(lig_heavy, prot_heavy)
    dist = md.compute_distances(traj, pairs) * 10
    dmin = dist.min(axis=1)
    out["ligand_rmsd_mean_A"] = float(lrmsd.mean())
    out["ligand_min_dist_mean_A"] = float(dmin.mean())
    _series(F, "ligand_rmsd.png", t, [lrmsd], None, "Time (ns)", "RMSD (Å)", "Ligand RMSD (protein-fitted)", "Ligand",
            "Movement of the ligand inside the pocket after fitting the protein. Low and flat means a stable pose.",
            ["time_ns", "ligand_rmsd_A"])
    _series(F, "ligand_distance.png", t, [dmin], None, "Time (ns)", "Distance (Å)",
            "Minimum protein–ligand distance", "Ligand",
            "Closest heavy-atom distance between ligand and protein. Values above ~5 Å mean the ligand left the pocket.",
            ["time_ns", "min_distance_A"])

    res_of = np.array([top.atom(int(p[1])).residue.index for p in pairs])
    close = dist < 4.0
    res_ids = np.unique(res_of)
    freq = np.array([close[:, res_of == r].any(axis=1).mean() for r in res_ids])
    keep = np.argsort(freq)[::-1][:20]
    keep = keep[freq[keep] > 0.05]
    if len(keep):
        names = [str(top.residue(int(res_ids[k]))) for k in keep]
        fig, ax = plt.subplots(figsize=(6.4, 3.2))
        ax.bar(names, freq[keep] * 100, color=C2)
        ax.set_ylabel("Contact frequency (%)")
        ax.set_title("Key binding residues (within 4 Å of ligand)")
        plt.setp(ax.get_xticklabels(), rotation=60, ha="right", fontsize=7)
        _csv(F.path("ligand_contacts.csv"), ["residue", "contact_pct"], [names, freq[keep] * 100])
        F.save(fig, "ligand_contacts.png", "Key binding residues", "Ligand",
               "Residues that touch the ligand most often: the interaction fingerprint of the pocket.",
               "ligand_contacts.csv")

    ligset = set(lig.tolist())
    counts, occ = [], {}
    for frame in md.wernet_nilsson(traj):
        n = 0
        for d, _h, a in frame:
            if (d in ligset) != (a in ligset):
                n += 1
                key = f"{top.atom(int(d))} - {top.atom(int(a))}"
                occ[key] = occ.get(key, 0) + 1
        counts.append(n)
    counts = np.array(counts)
    out["ligand_hbonds_mean"] = float(counts.mean())
    _series(F, "ligand_hbonds.png", t, [counts], None, "Time (ns)", "Count", "Protein–ligand hydrogen bonds", "Ligand",
            "Hydrogen bonds between the ligand and the protein in each frame.", ["time_ns", "ligand_hbonds"],
            smooth=False)
    if occ:
        items = sorted(occ.items(), key=lambda kv: -kv[1])[:15]
        _csv(F.path("ligand_hbond_occupancy.csv"), ["donor - acceptor", "occupancy_pct"],
             [[k for k, _ in items], [v / traj.n_frames * 100 for _, v in items]])

    sub, _ = _subsample(traj.atom_slice(np.concatenate([top.select("protein"), lig])), 250)
    sas = md.shrake_rupley(sub, mode="atom") * 100
    ls = sas[:, sub.topology.select("resname LIG")].sum(axis=1)
    _series(F, "ligand_sasa.png", sub.time / 1000.0, [ls], None, "Time (ns)", "SASA (Å²)", "Ligand SASA in complex",
            "Ligand", "Ligand surface still exposed to water. Lower values mean the ligand is buried in the pocket.",
            ["time_ns", "ligand_sasa_A2"])


def a_mmgbsa(F, out):
    p = F.path("mmgbsa.csv")
    if not os.path.exists(p):
        return
    rows = list(csv.DictReader(open(p)))
    if not rows:
        return
    tt = np.array([float(r["time_ns"]) for r in rows])
    dg = np.array([float(r["dG_bind_kJmol"]) for r in rows])
    out["mmgbsa_dG_mean_kJmol"] = float(dg.mean())
    out["mmgbsa_dG_sd_kJmol"] = float(dg.std())
    fig, ax = plt.subplots(figsize=(6.4, 3.2))
    ax.plot(tt, dg, color=C4, lw=1.2, marker="o", ms=2.5)
    ax.axhline(dg.mean(), color="#334155", lw=1, ls="--", label=f"Mean {dg.mean():.1f} ± {dg.std():.1f} kJ/mol")
    ax.set_xlabel("Time (ns)")
    ax.set_ylabel("ΔG bind (kJ/mol)")
    ax.set_title("MM-GBSA binding energy (GBn2, no entropy)")
    ax.legend(fontsize=8)
    F.save(fig, "mmgbsa.png", "MM-GBSA binding energy", "Ligand",
           "Single-trajectory MM-GBSA estimate per frame. Use it to compare ligands, not as an absolute affinity.",
           "mmgbsa.csv")


def a_thermo(F, out):
    logf = F.path("production_log.csv")
    if not os.path.exists(logf):
        return
    rows = list(csv.reader(open(logf)))
    if len(rows) < 3:
        return
    head = [h.strip('#" ') for h in rows[0]]
    data = np.array([[float(x) if x not in ("--", "", "nan") else np.nan for x in r] for r in rows[1:]])

    def col(name):
        idx = [i for i, h in enumerate(head) if h.startswith(name)]
        return data[:, idx[0]] if idx else None

    tt = col("Time") / 1000.0
    tt = tt - tt[0] + (tt[1] - tt[0])
    pot, tot = col("Potential Energy"), col("Total Energy")
    if pot is not None:
        ys, labs = [pot], ["Potential"]
        if tot is not None and np.isfinite(tot).any():
            ys.append(tot)
            labs.append("Total")
        _series(F, "energy.png", tt, ys, labs, "Time (ns)", "Energy (kJ/mol)", "System energy", "Simulation quality",
                "Potential and total energy of the whole system. They should fluctuate around a flat line.",
                ["time_ns"] + [lb.lower() + "_kJmol" for lb in labs], smooth=False)
    temp = col("Temperature")
    if temp is not None:
        out["temperature_mean_K"] = float(np.nanmean(temp))
        _series(F, "temperature.png", tt, [temp], None, "Time (ns)", "Temperature (K)", "Temperature",
                "Simulation quality", "Thermostat check: should stay near the target temperature.",
                ["time_ns", "temperature_K"], smooth=False)
    dens = col("Density")
    if dens is not None and np.isfinite(dens).any():
        out["density_mean_gmL"] = float(np.nanmean(dens))
        _series(F, "density.png", tt, [dens], None, "Time (ns)", "Density (g/mL)", "Density", "Simulation quality",
                "Barostat check: water boxes settle near 1.0 g/mL.", ["time_ns", "density_gmL"], smooth=False)
    vol = col("Box Volume")
    if vol is not None and np.isfinite(vol).any():
        _series(F, "volume.png", tt, [vol], None, "Time (ns)", "Volume (nm³)", "Box volume", "Simulation quality",
                "Periodic box volume under constant pressure.", ["time_ns", "volume_nm3"], smooth=False)


def write_report(F, out, title="MD Lab analysis report"):
    import matplotlib.image as mpimg
    from matplotlib.backends.backend_pdf import PdfPages
    with PdfPages(F.path("report.pdf")) as pdf:
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.92, title, fontsize=20, weight="bold", color="#0f172a")
        fig.text(0.08, 0.895, "Generated automatically by MD Lab", fontsize=10, color="#475569")
        y = 0.85
        for k, v in out.items():
            if isinstance(v, (int, float, str)) and y > 0.06:
                fig.text(0.08, y, k.replace("_", " "), fontsize=9, color="#334155")
                fig.text(0.55, y, f"{v:.4g}" if isinstance(v, float) else str(v), fontsize=9, color="#0f172a")
                y -= 0.022
        pdf.savefig(fig)
        plt.close(fig)
        for it in F.items:
            fig = plt.figure(figsize=(8.27, 11.69))
            ax = fig.add_axes([0.06, 0.3, 0.88, 0.6])
            ax.imshow(mpimg.imread(F.path(it["file"])))
            ax.axis("off")
            fig.text(0.06, 0.94, it["title"], fontsize=14, weight="bold")
            fig.text(0.06, 0.25, it["caption"], fontsize=10, wrap=True)
            pdf.savefig(fig)
            plt.close(fig)



def save_structures(F, traj, bb, n_frames=10):
    """Extra PDB files for PyMOL, VMD, ChimeraX and figures: first frame, average structure,
    the frame closest to the average, and a few evenly spaced frames as one multi-model PDB."""
    traj[0].save_pdb(F.path("first_frame.pdb"))
    avg = traj[0]
    avg.xyz = traj.xyz.mean(axis=0, keepdims=True)
    avg.save_pdb(F.path("average_structure.pdb"))
    d = np.sqrt(((traj.xyz[:, bb] - avg.xyz[:, bb]) ** 2).sum(axis=2).mean(axis=1))
    traj[int(np.argmin(d))].save_pdb(F.path("closest_to_average.pdb"))
    idx = np.unique(np.linspace(0, traj.n_frames - 1, min(n_frames, traj.n_frames)).round().astype(int))
    traj[idx].save_pdb(F.path("frames_multimodel.pdb"))


# --------------------------------------------------------------------------- entry point
def analyse(results_dir: str, has_ligand: bool = False, log=print) -> dict:
    F = Figs(results_dir, log)
    traj = md.load(F.path("trajectory_solute.xtc"), top=F.path("topology_solute.pdb"))
    try:  # keep complexes whole across periodic boundaries
        mols = traj.topology.find_molecules()
        anchors = [m for m in mols if any(a.residue.is_protein for a in m)][:1]
        traj.image_molecules(inplace=True, anchor_molecules=anchors,
                             other_molecules=[m for m in mols if m not in anchors])
    except Exception as e:
        log(f"Imaging skipped: {e}")
    top = traj.topology
    bb = top.select("protein and backbone")
    ca = top.select("protein and name CA")
    traj.superpose(traj, 0, atom_indices=bb)
    t = traj.time / 1000.0
    dt = (t[1] - t[0]) if len(t) > 1 else 0.0
    t = t - t[0] + dt  # time since start of production
    traj.time = t * 1000.0
    ptraj = traj.atom_slice(top.select("protein"))
    ptraj.time = traj.time
    out = {"frames": int(traj.n_frames), "length_ns": float(t[-1] if len(t) else 0), "residues": int(len(ca))}
    log(f"Analysis on {traj.n_frames} frames, {len(ca)} residues")

    rmsd = F.run("RMSD", a_rmsd, F, traj, t, bb, out)
    F.run("RMSF", a_rmsf, F, traj, ca, out)
    rg = F.run("Rg", a_rg, F, ptraj, t, out)
    F.run("SASA", a_sasa, F, ptraj, out)
    F.run("H-bonds", a_hbonds, F, ptraj, t, out)
    r2 = F.run("2D RMSD", a_rmsd2d, F, traj, bb)
    if r2 is not None and r2[0].n_frames >= 10:
        F.run("Clusters", a_clusters, F, r2[0], r2[1], out)
    proj = F.run("PCA", a_pca, F, traj, ca, out)
    F.run("FEL", a_fel, F, proj, rmsd, rg)
    F.run("DCCM", a_dccm, F, traj, ca)
    F.run("DSSP", a_dssp, F, ptraj, out)
    F.run("Contacts", a_contacts, F, traj, ca)
    if has_ligand:
        F.run("Ligand", a_ligand, F, traj, t, out)
        F.run("MM-GBSA", a_mmgbsa, F, out)
    F.run("Thermodynamics", a_thermo, F, out)

    traj[-1].save_pdb(F.path("final_solute.pdb"))
    F.run("Structures", save_structures, F, traj, bb)
    with open(F.path("figures.json"), "w") as f:
        json.dump(F.items, f, indent=1)
    F.run("Report", write_report, F, out)
    out["figures"] = len(F.items)
    log(f"Analysis finished: {len(F.items)} figures")
    return out
