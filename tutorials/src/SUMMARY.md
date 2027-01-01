# Summary

[Introduction](introduction.md)
[What you can build](applications.md)
[Why DhruvaOS, and when not to use it](why.md)
[What you need](what_you_need.md)

# Beginner

- [First boot in QEMU (no hardware)](beginner/01_first_boot_qemu.md)
- [The real board: card, serial cable, first login](beginner/02_real_board.md)
- [How files survive a power cut: file systems from zero](beginner/03b_how_files_survive.md)
- [Files: write, read, rename, delete](beginner/03_files.md)
- [Users and permissions](beginner/04_users_permissions.md)
- [WiFi, network and time](beginner/05_wifi_network_time.md)
- [Rebooting and powering off safely](beginner/06_power.md)
- [What makes it a real-time OS: tasks, priorities, preemption, locks](beginner/07_rtos_basics.md)

# Intermediate

- [Updating the kernel (A/B slots)](intermediate/01_kernel_update.md)
- [SSH and SCP](intermediate/02_ssh_scp.md)
- [Large files: streams](intermediate/03_streams.md)
- [Very large files: the bulk store](intermediate/03b_bulk.md)
- [GPIO and bit-banged protocols](intermediate/04_gpio.md)
- [I2C and SPI on any pins](intermediate/04c_i2c_spi.md)
- [I2C and SPI with the hardware controllers](intermediate/04d_i2c_spi_controllers.md)
- [Sound out of the headphone jack](intermediate/04b_audio.md)
- [A microphone: listen, record, stream to the PC](intermediate/04c_microphone.md)
- [Bluetooth: keyboard, phone setup, audio](intermediate/05_bluetooth.md)
- [The board as a WiFi access point](intermediate/06_access_point.md)
- [MQTT: publish and subscribe with a broker](intermediate/08_mqtt.md)
- [IPv6: the board on both kinds of network](intermediate/09_ipv6.md)
- [Finding the board by name: mDNS and multicast](intermediate/10_mdns.md)
- [Home Assistant: the board appears by itself](intermediate/11_home_assistant.md)
- [Remote syslog: the logs on your log server](intermediate/12_syslog.md)
- [WireGuard: reach the board from anywhere](intermediate/13_wireguard.md)
- [CoAP: the board's sensors over REST-on-UDP](intermediate/14_coap.md)
- [Pulling kernel updates over HTTPS (SUIT)](intermediate/15_update_pull.md)
- [SNMP: monitoring the board from a network manager](intermediate/16_snmp.md)
- [When something goes wrong: diagnosis](intermediate/07_diagnosis.md)

# Advanced

- [Building from source and build profiles](advanced/01_build_profiles.md)
- [Real-time: priorities, budgets, latency](advanced/02_realtime.md)
- [The security model](advanced/03_security.md)
- [Adding a shell command](advanced/04_add_command.md)
- [Testing: QEMU suite, soak, real-hardware gate](advanced/05_testing.md)
- [Your own commands and protocols](advanced/06_commands_protocols.md)
- [Your own tasks: from source to a running RTOS task](advanced/07_tasks.md)
- [Message queues and event flags: tasks working together](advanced/08_message_queues.md)
- [Many tasks: 32, 48 and more, while keeping deadlines](advanced/09_many_tasks.md)
- [Shared data under stress: critical sections without deadlock](advanced/10_shared_data.md)
- [Shipping a product: the software bill of materials](advanced/11_sbom.md)
- [TCP under loss: congestion control and the retransmission timer](advanced/12_tcp_congestion.md)

---

[FAQ](faq.md)
