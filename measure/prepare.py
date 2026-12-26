"""usage: prepare.py CHECKOUT   Makes a base or fix commit measurable: the published version
(v0.4.0 has no release yet), two timing prints and one early stop. Nothing else changes."""
import pathlib, re, shutil, sys

root = pathlib.Path(sys.argv[1])
for name in ('src/runtime_acquire.rs', 'src/runtime_extract.rs'):
    path = root / name
    path.write_text(path.read_text().replace('0.4.0', '0.3.1'))


def edit(name, old, new):
    path = root / name
    text = path.read_text()
    assert text.count(old) == 1, (name, old, text.count(old))
    path.write_text(text.replace(old, new))


edit('src/runtime_download.rs', '    let (mut response, final_url) = get_final(',
     '    let began = std::time::Instant::now();\n    let (mut response, final_url) = get_final(')
edit('src/runtime_download.rs', '    let actual_hash = hex_digest(hasher.finalize());',
     '    eprintln!("PHASE fetch_{expected_size} {:.4}", began.elapsed().as_secs_f64());\n'
     '    let actual_hash = hex_digest(hasher.finalize());')
edit('src/runtime_acquire.rs', '    let extraction =\n', """    if std::env::var("P_DOWNLOAD_ONLY").is_ok() {
        bail!("downloads finished, stopping as asked");
    }
    let began = Instant::now();
    let extraction =
""")
edit('src/runtime_acquire.rs', '    validate_extraction(&extraction, catalog)?;', """    eprintln!("PHASE extract {:.4}", began.elapsed().as_secs_f64());
    validate_extraction(&extraction, catalog)?;""")
(root / 'examples').mkdir(exist_ok=True)
shutil.copy(pathlib.Path(__file__).parent.parent / 'examples/bench_acquire.rs', root / 'examples')
