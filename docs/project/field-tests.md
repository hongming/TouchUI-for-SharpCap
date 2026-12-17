# Share a field report

Check [tested configurations](../COMPATIBILITY.md) first. A report on one feature or one driver is useful. Leave anything you did not try marked **untested**.

1. Record the TouchUI build, Windows and SharpCap versions, camera, mount model, driver version, mount mode and browser. Say which devices were simulated.
2. Start locally. Confirm camera identity, adjust exposure and check a saved frame. Record the result of each step separately.
3. Only test motion under direct supervision with clear travel, verified mount identity and a physical stop available. Check release and stop confirmation before any further motion. If the stop is uncertain, check the mount immediately and suspend testing. Never assume a network failure stopped motion.
4. Record manual direction controls, GoTo, Tracking, plate solving and explicit Solve + Sync separately. A successful solve alone says nothing about Sync.
5. For phones, record pairing, controls and preview separately. Use a trusted private network and disable LAN access afterwards.

For each check, give steps, expected and actual results, and **passed / failed / untested**. Remove addresses, serial numbers, personal paths, credentials, codes, QR images and session links from all attachments. Use the [hardware report form](https://github.com/hongming/TouchUI-for-SharpCap/issues/new?template=hardware_compatibility.yml). Report security concerns [privately](../../SECURITY.md).
